/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room LayerManager client (libilmClient.gpp.so.1) for the unit's own
 * iDrive: the GENIVI IVI LayerManagement client interface, served by the
 * simulator's display server instead of the unit's LayerManagerService.
 *
 * The interface is GENIVI's (public). What the unit's build differs in was read
 * from its client library's argument handling: t_ilm_float is a double, the
 * surface properties keep four more words after the destination rectangle, and
 * two calls redirect a surface.
 *
 * Calls iDrive imports are served. The others answer ILM_ERROR_NOT_IMPLEMENTED.
 */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/slog.h>
#include <sys/slogcodes.h>
#include <unistd.h>

#include "sim_gpu_proto.h"

typedef uint32_t t_ilm_uint;
typedef int32_t t_ilm_int;
typedef uint32_t t_ilm_bool;
typedef double t_ilm_float;
typedef t_ilm_uint t_ilm_layer;
typedef t_ilm_uint t_ilm_surface;
typedef t_ilm_uint t_ilm_display;

enum {
    ILM_SUCCESS = 0,
    ILM_FAILED = 1,
    ILM_ERROR_INVALID_ARGUMENTS = 2,
    ILM_ERROR_ON_CONNECTION = 3,
    ILM_ERROR_RESOURCE_ALREADY_INUSE = 4,
    ILM_ERROR_RESOURCE_NOT_FOUND = 5,
    ILM_ERROR_NOT_IMPLEMENTED = 6
};

struct ilmSurfaceProperties {
    t_ilm_float opacity;
    t_ilm_uint sourceX, sourceY, sourceWidth, sourceHeight;
    t_ilm_uint origSourceWidth, origSourceHeight;
    t_ilm_uint destX, destY, destWidth, destHeight;
    t_ilm_uint unit[4]; /* the unit's additions: not known, zero */
    t_ilm_uint orientation;
    t_ilm_bool visibility;
    t_ilm_uint frameCounter, drawCounter, updateCounter;
    t_ilm_uint pixelformat;
    t_ilm_uint nativeSurface;
    t_ilm_uint inputDevicesAcceptance;
    t_ilm_bool chromaKeyEnabled;
    t_ilm_uint chromaKeyRed, chromaKeyGreen, chromaKeyBlue;
    t_ilm_int creatorPid;
};

typedef char ilm_props_size[sizeof(struct ilmSurfaceProperties) == 120 ? 1 : -1];

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static int g_fd = -1;
static unsigned g_logged = 0;

/* The first calls go to the system log (NBT_SIM_ILM_LOG=1: all of them). */
static void note(const char *fmt, ...)
{
    static int all = -1;
    char text[240];
    va_list ap;

    if (all < 0) {
        const char *e = getenv("NBT_SIM_ILM_LOG");
        all = e && *e == '1';
    }
    if (!all && g_logged >= 400u) {
        return;
    }
    ++g_logged;
    va_start(ap, fmt);
    vsnprintf(text, sizeof(text), fmt, ap);
    va_end(ap);
    (void)slogf(_SLOG_SETCODE(_SLOGC_TEST, 0), _SLOG_INFO, "[sim-ilm] %d %s", (int)getpid(), text);
}

static int dev(void)
{
    pthread_mutex_lock(&g_lock);
    if (g_fd < 0) {
        g_fd = open(SIM_GPU_DEV_PATH, O_RDWR);
    }
    pthread_mutex_unlock(&g_lock);
    return g_fd;
}

static int code(int err)
{
    switch (err) {
    case EOK: return ILM_SUCCESS;
    case ENOENT: return ILM_ERROR_RESOURCE_NOT_FOUND;
    case EINVAL: return ILM_ERROR_INVALID_ARGUMENTS;
    case ENOTSUP: case ENOSYS: return ILM_ERROR_NOT_IMPLEMENTED;
    default: return ILM_FAILED;
    }
}

static int call(SimDevIlm *req)
{
    int fd = dev();
    if (fd < 0) {
        return ILM_ERROR_ON_CONNECTION;
    }
    return code(devctl(fd, DCMD_SIM_ILM, req, sizeof(*req), NULL));
}

static int simple(uint32_t op, uint32_t id, int32_t a0, int32_t a1, int32_t a2, int32_t a3)
{
    SimDevIlm req;
    memset(&req, 0, sizeof(req));
    req.op = op;
    req.id = id;
    req.a[0] = a0; req.a[1] = a1; req.a[2] = a2; req.a[3] = a3;
    return call(&req);
}

static int set_ids(uint32_t op, uint32_t id, const t_ilm_uint *ids, t_ilm_int number)
{
    SimDevIlm req;
    memset(&req, 0, sizeof(req));
    req.op = op;
    req.id = id;
    for (t_ilm_int i = 0; ids && i < number && req.n < SIM_ILM_MAX_IDS; ++i) {
        req.ids[req.n++] = ids[i];
    }
    return call(&req);
}

static int get_ids(uint32_t op, uint32_t id, t_ilm_int *length, t_ilm_uint **array)
{
    SimDevIlm req;
    int rc;

    if (!length || !array) {
        return ILM_ERROR_INVALID_ARGUMENTS;
    }
    memset(&req, 0, sizeof(req));
    req.op = op;
    req.id = id;
    rc = call(&req);
    if (rc != ILM_SUCCESS) {
        return rc;
    }
    /* The caller frees it. */
    *array = (t_ilm_uint *)malloc(sizeof(t_ilm_uint) * (req.n ? req.n : 1u));
    if (!*array) {
        return ILM_FAILED;
    }
    memcpy(*array, req.ids, sizeof(t_ilm_uint) * req.n);
    *length = (t_ilm_int)req.n;
    return ILM_SUCCESS;
}

static int surface_prop(int dcmd, t_ilm_surface id, uint32_t visible,
                        t_ilm_int x, t_ilm_int y, t_ilm_int w, t_ilm_int h)
{
    SimDevSurfaceProp prop;
    int fd = dev();
    if (fd < 0) {
        return ILM_ERROR_ON_CONNECTION;
    }
    memset(&prop, 0, sizeof(prop));
    prop.surface_id = id;
    prop.visible = visible;
    prop.x = x; prop.y = y; prop.w = w; prop.h = h;
    return code(devctl(fd, dcmd, &prop, sizeof(prop), NULL));
}

/* --- life cycle --- */

int ilm_init(void)
{
    int ok = dev() >= 0;
    note("ilm_init %s", ok ? "ok" : "no display server");
    return ok ? ILM_SUCCESS : ILM_ERROR_ON_CONNECTION;
}

t_ilm_bool ilm_isInitialized(void)
{
    return g_fd >= 0;
}

int ilm_destroy(void)
{
    note("ilm_destroy");
    pthread_mutex_lock(&g_lock);
    if (g_fd >= 0) {
        close(g_fd);
        g_fd = -1;
    }
    pthread_mutex_unlock(&g_lock);
    return ILM_SUCCESS;
}

/* Every change is applied at once: nothing is left to commit. */
int ilm_commitChanges(void)
{
    return dev() >= 0 ? ILM_SUCCESS : ILM_ERROR_ON_CONNECTION;
}

/* --- display and layers --- */

int ilm_displaySetRenderOrder(t_ilm_display display, t_ilm_layer *layers, t_ilm_uint number)
{
    int rc = set_ids(SIM_ILM_DISPLAY_SET_ORDER, display, layers, (t_ilm_int)number);
    note("ilm_displaySetRenderOrder display=%u n=%u first=0x%x -> %d", display, number,
         layers && number ? layers[0] : 0u, rc);
    return rc;
}

int ilm_getLayerIDs(t_ilm_int *length, t_ilm_layer **array)
{
    int rc = get_ids(SIM_ILM_LAYER_LIST, 0, length, array);
    note("ilm_getLayerIDs -> %d n=%d", rc, rc == ILM_SUCCESS ? *length : -1);
    return rc;
}

int ilm_getSurfaceIDs(t_ilm_int *length, t_ilm_surface **array)
{
    int rc = get_ids(SIM_ILM_SURFACE_LIST, 0, length, array);
    note("ilm_getSurfaceIDs -> %d n=%d", rc, rc == ILM_SUCCESS ? *length : -1);
    return rc;
}

int ilm_getSurfaceIDsOnLayer(t_ilm_layer layer, t_ilm_int *length, t_ilm_surface **array)
{
    int rc = get_ids(SIM_ILM_LAYER_GET_ORDER, layer, length, array);
    note("ilm_getSurfaceIDsOnLayer 0x%x -> %d n=%d", layer, rc, rc == ILM_SUCCESS ? *length : -1);
    return rc;
}

int ilm_layerCreateWithDimension(t_ilm_layer *layer, t_ilm_uint width, t_ilm_uint height)
{
    SimDevIlm req;
    int rc;

    if (!layer) {
        return ILM_ERROR_INVALID_ARGUMENTS;
    }
    memset(&req, 0, sizeof(req));
    req.op = SIM_ILM_LAYER_CREATE;
    req.id = *layer == 0xffffffffu ? 0u : *layer; /* INVALID_ID: the service picks */
    req.a[0] = (int32_t)width;
    req.a[1] = (int32_t)height;
    rc = call(&req);
    note("ilm_layerCreateWithDimension 0x%x %ux%u -> %d id=0x%x", *layer, width, height, rc, req.id);
    if (rc == ILM_SUCCESS) {
        *layer = req.id;
    }
    return rc;
}

int ilm_layerRemove(t_ilm_layer layer)
{
    int rc = simple(SIM_ILM_LAYER_REMOVE, layer, 0, 0, 0, 0);
    note("ilm_layerRemove 0x%x -> %d", layer, rc);
    return rc;
}

int ilm_layerAddSurface(t_ilm_layer layer, t_ilm_surface surface)
{
    int rc = simple(SIM_ILM_LAYER_ADD_SURFACE, layer, (int32_t)surface, 0, 0, 0);
    note("ilm_layerAddSurface 0x%x surface=%u -> %d", layer, surface, rc);
    return rc;
}

int ilm_layerRemoveSurface(t_ilm_layer layer, t_ilm_surface surface)
{
    int rc = simple(SIM_ILM_LAYER_DEL_SURFACE, layer, (int32_t)surface, 0, 0, 0);
    note("ilm_layerRemoveSurface 0x%x surface=%u -> %d", layer, surface, rc);
    return rc;
}

int ilm_layerSetRenderOrder(t_ilm_layer layer, t_ilm_surface *surfaces, t_ilm_int number)
{
    int rc = set_ids(SIM_ILM_LAYER_SET_ORDER, layer, surfaces, number);
    note("ilm_layerSetRenderOrder 0x%x n=%d first=%u -> %d", layer, number,
         surfaces && number > 0 ? surfaces[0] : 0u, rc);
    return rc;
}

int ilm_layerSetVisibility(t_ilm_layer layer, t_ilm_bool visible)
{
    int rc = simple(SIM_ILM_LAYER_SET_VISIBLE, layer, visible ? 1 : 0, 0, 0, 0);
    note("ilm_layerSetVisibility 0x%x %u -> %d", layer, visible, rc);
    return rc;
}

int ilm_layerGetVisibility(t_ilm_layer layer, t_ilm_bool *visible)
{
    SimDevIlm req;
    int rc;

    if (!visible) {
        return ILM_ERROR_INVALID_ARGUMENTS;
    }
    memset(&req, 0, sizeof(req));
    req.op = SIM_ILM_LAYER_GET;
    req.id = layer;
    rc = call(&req);
    if (rc == ILM_SUCCESS) {
        *visible = req.a[SIM_ILM_L_VISIBLE] ? 1u : 0u;
    }
    note("ilm_layerGetVisibility 0x%x -> %d %d", layer, rc, rc == ILM_SUCCESS ? (int)*visible : -1);
    return rc;
}

int ilm_layerSetOpacity(t_ilm_layer layer, t_ilm_float opacity)
{
    int rc = simple(SIM_ILM_LAYER_SET_OPACITY, layer, (int32_t)(opacity * 1000.0 + 0.5), 0, 0, 0);
    note("ilm_layerSetOpacity 0x%x %d/1000 -> %d", layer, (int)(opacity * 1000.0 + 0.5), rc);
    return rc;
}

int ilm_layerSetSourceRectangle(t_ilm_layer layer, t_ilm_uint x, t_ilm_uint y,
                                t_ilm_uint width, t_ilm_uint height)
{
    int rc = simple(SIM_ILM_LAYER_SET_SRC, layer, (int32_t)x, (int32_t)y, (int32_t)width,
                    (int32_t)height);
    note("ilm_layerSetSourceRectangle 0x%x %u,%u %ux%u -> %d", layer, x, y, width, height, rc);
    return rc;
}

int ilm_layerSetDestinationRectangle(t_ilm_layer layer, t_ilm_int x, t_ilm_int y,
                                     t_ilm_int width, t_ilm_int height)
{
    int rc = simple(SIM_ILM_LAYER_SET_DST, layer, x, y, width, height);
    note("ilm_layerSetDestinationRectangle 0x%x %d,%d %dx%d -> %d", layer, x, y, width, height, rc);
    return rc;
}

/* No notification ever comes: only our clients change a layer, and they are told
 * by the call's result. */
int ilm_layerAddNotification(t_ilm_layer layer, void *callback)
{
    note("ilm_layerAddNotification 0x%x %p", layer, callback);
    return callback ? ILM_SUCCESS : ILM_ERROR_INVALID_ARGUMENTS;
}

int ilm_layerRemoveNotification(t_ilm_layer layer)
{
    note("ilm_layerRemoveNotification 0x%x", layer);
    return ILM_SUCCESS;
}

/* --- surfaces --- */

int ilm_getPropertiesOfSurface(t_ilm_uint surface, struct ilmSurfaceProperties *out)
{
    SimDevIlm req;
    int rc;

    if (!out) {
        return ILM_ERROR_INVALID_ARGUMENTS;
    }
    memset(&req, 0, sizeof(req));
    req.op = SIM_ILM_SURFACE_GET;
    req.id = surface;
    rc = call(&req);
    note("ilm_getPropertiesOfSurface %u -> %d", surface, rc);
    if (rc != ILM_SUCCESS) {
        return rc;
    }
    memset(out, 0, sizeof(*out));
    out->opacity = 1.0;
    out->sourceX = (t_ilm_uint)req.a[SIM_ILM_S_SRC_X];
    out->sourceY = (t_ilm_uint)req.a[SIM_ILM_S_SRC_Y];
    out->sourceWidth = (t_ilm_uint)req.a[SIM_ILM_S_SRC_W];
    out->sourceHeight = (t_ilm_uint)req.a[SIM_ILM_S_SRC_H];
    out->origSourceWidth = (t_ilm_uint)req.a[SIM_ILM_S_BUF_W];
    out->origSourceHeight = (t_ilm_uint)req.a[SIM_ILM_S_BUF_H];
    out->destX = (t_ilm_uint)req.a[SIM_ILM_S_DST_X];
    out->destY = (t_ilm_uint)req.a[SIM_ILM_S_DST_Y];
    out->destWidth = (t_ilm_uint)req.a[SIM_ILM_S_DST_W];
    out->destHeight = (t_ilm_uint)req.a[SIM_ILM_S_DST_H];
    out->visibility = req.a[SIM_ILM_S_VISIBLE] ? 1u : 0u;
    out->frameCounter = (t_ilm_uint)req.a[SIM_ILM_S_FRAMES];
    out->drawCounter = out->frameCounter;
    out->updateCounter = out->frameCounter;
    out->pixelformat = 2u; /* ILM_PIXELFORMAT_RGBA_8888 */
    out->nativeSurface = (t_ilm_uint)req.a[SIM_ILM_S_NATIVE];
    out->creatorPid = req.a[SIM_ILM_S_PID];
    return ILM_SUCCESS;
}

int ilm_surfaceSetVisibility(t_ilm_surface surface, t_ilm_bool visible)
{
    int rc = surface_prop(DCMD_SIM_SET_SURF_VIS, surface, visible ? 1u : 0u, 0, 0, 0, 0);
    note("ilm_surfaceSetVisibility %u %u -> %d", surface, visible, rc);
    return rc;
}

int ilm_surfaceSetSourceRectangle(t_ilm_surface surface, t_ilm_int x, t_ilm_int y,
                                  t_ilm_int width, t_ilm_int height)
{
    int rc = surface_prop(DCMD_SIM_SET_SURF_SRC, surface, 0, x, y, width, height);
    note("ilm_surfaceSetSourceRectangle %u %d,%d %dx%d -> %d", surface, x, y, width, height, rc);
    return rc;
}

int ilm_surfaceSetDestinationRectangle(t_ilm_surface surface, t_ilm_int x, t_ilm_int y,
                                       t_ilm_int width, t_ilm_int height)
{
    int rc = surface_prop(DCMD_SIM_SET_SURF_DST, surface, 0, x, y, width, height);
    note("ilm_surfaceSetDestinationRectangle %u %d,%d %dx%d -> %d", surface, x, y, width, height, rc);
    return rc;
}

/* The unit's additions: a surface's picture sent somewhere else (the second
 * argument's meaning is not known). Taken and recorded, nothing moves. */
int ilm_startSurfaceRedirect(t_ilm_surface surface, t_ilm_uint target)
{
    note("ilm_startSurfaceRedirect %u 0x%x", surface, target);
    return ILM_SUCCESS;
}

int ilm_stopSurfaceRedirect(t_ilm_surface surface)
{
    note("ilm_stopSurfaceRedirect %u", surface);
    return ILM_SUCCESS;
}

/* --- the rest of the unit library's names --- */

#define ILM_NOT_SERVED(name) \
    int name(void) { note(#name ": not served"); return ILM_ERROR_NOT_IMPLEMENTED; }

ILM_NOT_SERVED(ilm_GetKeyboardFocusSurfaceId)
ILM_NOT_SERVED(ilm_GetOptimizationMode)
ILM_NOT_SERVED(ilm_SetKeyboardFocusOn)
ILM_NOT_SERVED(ilm_SetOptimizationMode)
ILM_NOT_SERVED(ilm_UpdateInputEventAcceptanceOn)
ILM_NOT_SERVED(ilm_getLayerIDsOnScreen)
ILM_NOT_SERVED(ilm_getNumberOfHardwareLayers)
ILM_NOT_SERVED(ilm_getPropertiesOfLayer)
ILM_NOT_SERVED(ilm_getPropertiesOfScreen)
ILM_NOT_SERVED(ilm_getScreenIDs)
ILM_NOT_SERVED(ilm_getScreenResolution)
ILM_NOT_SERVED(ilm_layerGetBrightness)
ILM_NOT_SERVED(ilm_layerGetCapabilities)
ILM_NOT_SERVED(ilm_layerGetContrast)
ILM_NOT_SERVED(ilm_layerGetDimension)
ILM_NOT_SERVED(ilm_layerGetOpacity)
ILM_NOT_SERVED(ilm_layerGetOrientation)
ILM_NOT_SERVED(ilm_layerGetPosition)
ILM_NOT_SERVED(ilm_layerGetSaturation)
ILM_NOT_SERVED(ilm_layerGetTint)
ILM_NOT_SERVED(ilm_layerGetType)
ILM_NOT_SERVED(ilm_layerSetBrightness)
ILM_NOT_SERVED(ilm_layerSetBrightnessEx)
ILM_NOT_SERVED(ilm_layerSetChromaKey)
ILM_NOT_SERVED(ilm_layerSetContrast)
ILM_NOT_SERVED(ilm_layerSetContrastEx)
ILM_NOT_SERVED(ilm_layerSetDimension)
ILM_NOT_SERVED(ilm_layerSetOrientation)
ILM_NOT_SERVED(ilm_layerSetPosition)
ILM_NOT_SERVED(ilm_layerSetSaturation)
ILM_NOT_SERVED(ilm_layerSetSaturationEx)
ILM_NOT_SERVED(ilm_layerSetTint)
ILM_NOT_SERVED(ilm_layerSetTintEx)
ILM_NOT_SERVED(ilm_layerTypeGetCapabilities)
ILM_NOT_SERVED(ilm_removeSynchronizedSurfaces)
ILM_NOT_SERVED(ilm_screenAddNotification)
ILM_NOT_SERVED(ilm_screenRemoveNotification)
ILM_NOT_SERVED(ilm_setSynchronizedSurfaces)
ILM_NOT_SERVED(ilm_surfaceAddNotification)
ILM_NOT_SERVED(ilm_surfaceCreate)
ILM_NOT_SERVED(ilm_surfaceGetBrightness)
ILM_NOT_SERVED(ilm_surfaceGetContrast)
ILM_NOT_SERVED(ilm_surfaceGetDimension)
ILM_NOT_SERVED(ilm_surfaceGetOpacity)
ILM_NOT_SERVED(ilm_surfaceGetOrientation)
ILM_NOT_SERVED(ilm_surfaceGetPixelformat)
ILM_NOT_SERVED(ilm_surfaceGetPosition)
ILM_NOT_SERVED(ilm_surfaceGetSaturation)
ILM_NOT_SERVED(ilm_surfaceGetTint)
ILM_NOT_SERVED(ilm_surfaceGetVisibility)
ILM_NOT_SERVED(ilm_surfaceInitialize)
ILM_NOT_SERVED(ilm_surfaceRemove)
ILM_NOT_SERVED(ilm_surfaceRemoveNativeContent)
ILM_NOT_SERVED(ilm_surfaceRemoveNotification)
ILM_NOT_SERVED(ilm_surfaceSetBrightness)
ILM_NOT_SERVED(ilm_surfaceSetBrightnessEx)
ILM_NOT_SERVED(ilm_surfaceSetChromaKey)
ILM_NOT_SERVED(ilm_surfaceSetContrast)
ILM_NOT_SERVED(ilm_surfaceSetContrastEx)
ILM_NOT_SERVED(ilm_surfaceSetDimension)
ILM_NOT_SERVED(ilm_surfaceSetNativeContent)
ILM_NOT_SERVED(ilm_surfaceSetOpacity)
ILM_NOT_SERVED(ilm_surfaceSetOrientation)
ILM_NOT_SERVED(ilm_surfaceSetPosition)
ILM_NOT_SERVED(ilm_surfaceSetSaturation)
ILM_NOT_SERVED(ilm_surfaceSetSaturationEx)
ILM_NOT_SERVED(ilm_surfaceSetTint)
ILM_NOT_SERVED(ilm_surfaceSetTintEx)
ILM_NOT_SERVED(ilm_surfaceSetViewport)
ILM_NOT_SERVED(ilm_surfaceSetZOrder)
ILM_NOT_SERVED(ilm_takeLayerScreenshot)
ILM_NOT_SERVED(ilm_takeScreenshot)
ILM_NOT_SERVED(ilm_takeSurfaceScreenshot)
