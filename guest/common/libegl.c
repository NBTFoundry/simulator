/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room EGL 1.4 shim (`libEGL.so.1`) delegating surfaces to libscreen.so.1
 * and GLES 2.0 contexts/draws to libGLESv2.so.1.
 */
#include <EGL/egl.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "sim_gpu_proto.h"

typedef int (*sim_gl_run_fn)(void *win_ctx, const char *shm_name, uint32_t cmd_bytes,
                             uint32_t is_swap, uint32_t swap_interval,
                             uint32_t *out_res_bytes, int32_t *out_status);

/* From libscreen.so.1 */
extern int sim_screen_ensure_gl(void *vwin, uint32_t *out_surface_id, uint32_t *out_native_id,
                                int *out_w, int *out_h, int *out_format);
extern int sim_screen_gl_run(void *vwin, const char *shm_name, uint32_t cmd_bytes,
                             uint32_t is_swap, uint32_t swap_interval,
                             uint32_t *out_res_bytes, int32_t *out_status);

/* Linux (guest/entrynav2/egl_wayland.c): its windows are the Wayland compositor's too. */
#ifdef __linux__
extern void sim_win_display(void *native_display);
extern void sim_win_swapped(void *win, int swap_interval);
extern void sim_win_gone(void *win);
#else
#define sim_win_display(d) ((void)(d))
#define sim_win_swapped(w, i) ((void)(w))
#define sim_win_gone(w) ((void)(w))
#endif

/* From libGLESv2.so.1 */
extern int sim_gles_bind_context(void *win_ctx, sim_gl_run_fn run_fn);
extern int sim_gles_flush_swap(int swap_interval);
extern void *sim_gles_get_proc(const char *name);

struct SimEglConfig {
    EGLint id;
    EGLint r, g, b, a, depth, stencil;
};

struct SimEglDisplay {
    int initialized;
    EGLint swap_interval;
};

struct SimEglSurface {
    void *screen_win;
    uint32_t surface_id;
    uint32_t native_id;
    int width;
    int height;
    int format;
    const struct SimEglConfig *cfg;
};

struct SimEglContext {
    const struct SimEglConfig *cfg;
    struct SimEglSurface *draw_surf;
};

static const struct SimEglConfig kConfigs[2] = {
    { 1, 8, 8, 8, 8, 24, 8 }, /* RGBA8888 */
    { 2, 8, 8, 8, 0, 24, 8 }, /* RGBX8888 */
};

static struct SimEglDisplay g_dpy;
static EGLint g_err = EGL_SUCCESS;
static EGLenum g_api = EGL_OPENGL_ES_API;
static struct SimEglContext *g_cur_ctx = NULL;
static struct SimEglSurface *g_cur_surf = NULL;

static int config_matches(const struct SimEglConfig *c, const EGLint *attribs)
{
    if (!attribs) {
        return 1;
    }
    for (int i = 0; attribs[i] != EGL_NONE; i += 2) {
        EGLint k = attribs[i];
        EGLint v = attribs[i + 1];
        if (v == EGL_DONT_CARE) {
            continue;
        }
        switch (k) {
        case EGL_SURFACE_TYPE:
            if ((v & ~EGL_WINDOW_BIT) != 0) {
                /* Accept if WINDOW_BIT is included */
                if (!(v & EGL_WINDOW_BIT)) return 0;
            }
            break;
        case EGL_RENDERABLE_TYPE:
            if (!(v & EGL_OPENGL_ES2_BIT)) return 0;
            break;
        case EGL_RED_SIZE:     if (c->r < v) return 0; break;
        case EGL_GREEN_SIZE:   if (c->g < v) return 0; break;
        case EGL_BLUE_SIZE:    if (c->b < v) return 0; break;
        case EGL_ALPHA_SIZE:   if (c->a < v) return 0; break;
        case EGL_DEPTH_SIZE:   if (c->depth < v) return 0; break;
        case EGL_STENCIL_SIZE: if (c->stencil < v) return 0; break;
        case EGL_CONFIG_ID:    if (c->id != v) return 0; break;
        default: break;
        }
    }
    return 1;
}

EGLAPI EGLint EGLAPIENTRY eglGetError(void)
{
    EGLint e = g_err;
    g_err = EGL_SUCCESS;
    return e;
}

EGLAPI EGLDisplay EGLAPIENTRY eglGetDisplay(EGLNativeDisplayType display_id)
{
    sim_win_display((void *)(uintptr_t)display_id);
    g_err = EGL_SUCCESS;
    return (EGLDisplay)&g_dpy;
}

EGLAPI EGLBoolean EGLAPIENTRY eglInitialize(EGLDisplay dpy, EGLint *major, EGLint *minor)
{
    if (dpy != (EGLDisplay)&g_dpy) {
        g_err = EGL_BAD_DISPLAY;
        return EGL_FALSE;
    }
    g_dpy.initialized = 1;
    g_dpy.swap_interval = 1;
    if (major) *major = 1;
    if (minor) *minor = 4;
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLBoolean EGLAPIENTRY eglTerminate(EGLDisplay dpy)
{
    if (dpy != (EGLDisplay)&g_dpy) {
        g_err = EGL_BAD_DISPLAY;
        return EGL_FALSE;
    }
    g_dpy.initialized = 0;
    g_cur_ctx = NULL;
    g_cur_surf = NULL;
    (void)sim_gles_bind_context(NULL, NULL);
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI const char *EGLAPIENTRY eglQueryString(EGLDisplay dpy, EGLint name)
{
    (void)dpy;
    g_err = EGL_SUCCESS;
    switch (name) {
    case EGL_VENDOR:      return "NBTFoundry";
    case EGL_VERSION:     return "1.4 NBT-Sim";
    case EGL_EXTENSIONS:  return "";
    case EGL_CLIENT_APIS: return "OpenGL_ES";
    default:              g_err = EGL_BAD_PARAMETER; return NULL;
    }
}

EGLAPI EGLBoolean EGLAPIENTRY eglBindAPI(EGLenum api)
{
    if (api != EGL_OPENGL_ES_API) {
        g_err = EGL_BAD_PARAMETER;
        return EGL_FALSE;
    }
    g_api = api;
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLenum EGLAPIENTRY eglQueryAPI(void)
{
    return g_api;
}

EGLAPI EGLBoolean EGLAPIENTRY eglGetConfigs(EGLDisplay dpy, EGLConfig *configs,
                                            EGLint config_size, EGLint *num_config)
{
    if (dpy != (EGLDisplay)&g_dpy || !num_config) {
        g_err = EGL_BAD_PARAMETER;
        return EGL_FALSE;
    }
    int n = 2;
    if (configs && config_size > 0) {
        int lim = config_size < n ? config_size : n;
        for (int i = 0; i < lim; ++i) {
            configs[i] = (EGLConfig)&kConfigs[i];
        }
        *num_config = lim;
    } else {
        *num_config = n;
    }
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLBoolean EGLAPIENTRY eglChooseConfig(EGLDisplay dpy, const EGLint *attrib_list,
                                              EGLConfig *configs, EGLint config_size,
                                              EGLint *num_config)
{
    if (dpy != (EGLDisplay)&g_dpy || !num_config) {
        g_err = EGL_BAD_PARAMETER;
        return EGL_FALSE;
    }
    int found = 0;
    for (int i = 0; i < 2; ++i) {
        if (!config_matches(&kConfigs[i], attrib_list)) {
            continue;
        }
        if (configs && found < config_size) {
            configs[found] = (EGLConfig)&kConfigs[i];
        }
        found++;
    }
    if (configs && found > config_size) {
        found = config_size;
    }
    *num_config = found;
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLBoolean EGLAPIENTRY eglGetConfigAttrib(EGLDisplay dpy, EGLConfig config,
                                                 EGLint attribute, EGLint *value)
{
    (void)dpy;
    const struct SimEglConfig *c = (const struct SimEglConfig *)config;
    if (!c || !value) {
        g_err = EGL_BAD_CONFIG;
        return EGL_FALSE;
    }
    switch (attribute) {
    case EGL_CONFIG_ID:       *value = c->id; break;
    case EGL_RED_SIZE:        *value = c->r; break;
    case EGL_GREEN_SIZE:      *value = c->g; break;
    case EGL_BLUE_SIZE:       *value = c->b; break;
    case EGL_ALPHA_SIZE:      *value = c->a; break;
    case EGL_BUFFER_SIZE:     *value = c->r + c->g + c->b + c->a; break;
    case EGL_DEPTH_SIZE:      *value = c->depth; break;
    case EGL_STENCIL_SIZE:    *value = c->stencil; break;
    case EGL_SURFACE_TYPE:    *value = EGL_WINDOW_BIT; break;
    case EGL_RENDERABLE_TYPE: *value = EGL_OPENGL_ES2_BIT; break;
    case EGL_NATIVE_VISUAL_ID:*value = c->a ? SIM_GPU_FMT_RGBA8888 : SIM_GPU_FMT_RGBX8888; break;
    default:                  *value = 0; break;
    }
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLSurface EGLAPIENTRY eglCreateWindowSurface(EGLDisplay dpy, EGLConfig config,
                                                     EGLNativeWindowType win,
                                                     const EGLint *attrib_list)
{
    (void)attrib_list;
    if (dpy != (EGLDisplay)&g_dpy || !config || !win) {
        g_err = EGL_BAD_NATIVE_WINDOW;
        return EGL_NO_SURFACE;
    }
    uint32_t sid = 0, nid = 0;
    int w = 0, h = 0, fmt = 0;
    if (sim_screen_ensure_gl((void *)(uintptr_t)win, &sid, &nid, &w, &h, &fmt) != 0) {
        g_err = EGL_BAD_ALLOC;
        return EGL_NO_SURFACE;
    }
    struct SimEglSurface *s = (struct SimEglSurface *)calloc(1, sizeof(*s));
    if (!s) {
        g_err = EGL_BAD_ALLOC;
        return EGL_NO_SURFACE;
    }
    s->screen_win = (void *)(uintptr_t)win;
    s->surface_id = sid;
    s->native_id = nid;
    s->width = w;
    s->height = h;
    s->format = fmt;
    s->cfg = (const struct SimEglConfig *)config;
    g_err = EGL_SUCCESS;
    return (EGLSurface)s;
}

EGLAPI EGLSurface EGLAPIENTRY eglCreatePbufferSurface(EGLDisplay dpy, EGLConfig config,
                                                      const EGLint *attrib_list)
{
    (void)dpy; (void)config; (void)attrib_list;
    g_err = EGL_BAD_MATCH;
    return EGL_NO_SURFACE;
}

EGLAPI EGLBoolean EGLAPIENTRY eglDestroySurface(EGLDisplay dpy, EGLSurface surface)
{
    (void)dpy;
    struct SimEglSurface *s = (struct SimEglSurface *)surface;
    if (s == g_cur_surf) {
        g_cur_surf = NULL;
    }
    if (s) {
        sim_win_gone(s->screen_win);
    }
    free(s);
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLBoolean EGLAPIENTRY eglQuerySurface(EGLDisplay dpy, EGLSurface surface,
                                              EGLint attribute, EGLint *value)
{
    (void)dpy;
    struct SimEglSurface *s = (struct SimEglSurface *)surface;
    if (!s || !value) {
        g_err = EGL_BAD_SURFACE;
        return EGL_FALSE;
    }
    switch (attribute) {
    case EGL_WIDTH:     *value = s->width; break;
    case EGL_HEIGHT:    *value = s->height; break;
    case EGL_CONFIG_ID: *value = s->cfg ? s->cfg->id : 1; break;
    default:            *value = 0; break;
    }
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLContext EGLAPIENTRY eglCreateContext(EGLDisplay dpy, EGLConfig config,
                                               EGLContext share_context,
                                               const EGLint *attrib_list)
{
    (void)share_context; (void)attrib_list;
    if (dpy != (EGLDisplay)&g_dpy || !config) {
        g_err = EGL_BAD_CONFIG;
        return EGL_NO_CONTEXT;
    }
    struct SimEglContext *c = (struct SimEglContext *)calloc(1, sizeof(*c));
    if (!c) {
        g_err = EGL_BAD_ALLOC;
        return EGL_NO_CONTEXT;
    }
    c->cfg = (const struct SimEglConfig *)config;
    g_err = EGL_SUCCESS;
    return (EGLContext)c;
}

EGLAPI EGLBoolean EGLAPIENTRY eglDestroyContext(EGLDisplay dpy, EGLContext ctx)
{
    (void)dpy;
    struct SimEglContext *c = (struct SimEglContext *)ctx;
    if (c == g_cur_ctx) {
        g_cur_ctx = NULL;
        (void)sim_gles_bind_context(NULL, NULL);
    }
    free(c);
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLBoolean EGLAPIENTRY eglMakeCurrent(EGLDisplay dpy, EGLSurface draw,
                                             EGLSurface read, EGLContext ctx)
{
    (void)read;
    if (dpy != (EGLDisplay)&g_dpy) {
        g_err = EGL_BAD_DISPLAY;
        return EGL_FALSE;
    }
    if (ctx == EGL_NO_CONTEXT || draw == EGL_NO_SURFACE) {
        g_cur_ctx = NULL;
        g_cur_surf = NULL;
        (void)sim_gles_bind_context(NULL, NULL);
        g_err = EGL_SUCCESS;
        return EGL_TRUE;
    }
    struct SimEglContext *c = (struct SimEglContext *)ctx;
    struct SimEglSurface *s = (struct SimEglSurface *)draw;
    if (sim_gles_bind_context(s->screen_win, sim_screen_gl_run) != 0) {
        g_err = EGL_BAD_ALLOC;
        return EGL_FALSE;
    }
    c->draw_surf = s;
    g_cur_ctx = c;
    g_cur_surf = s;
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLBoolean EGLAPIENTRY eglSwapBuffers(EGLDisplay dpy, EGLSurface surface)
{
    (void)dpy;
    struct SimEglSurface *s = (struct SimEglSurface *)surface;
    if (!s) {
        g_err = EGL_BAD_SURFACE;
        return EGL_FALSE;
    }
    if (sim_gles_flush_swap(g_dpy.swap_interval) != 0) {
        g_err = EGL_CONTEXT_LOST;
        return EGL_FALSE;
    }
    sim_win_swapped(s->screen_win, g_dpy.swap_interval);
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLBoolean EGLAPIENTRY eglSwapInterval(EGLDisplay dpy, EGLint interval)
{
    (void)dpy;
    g_dpy.swap_interval = interval ? 1 : 0;
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLBoolean EGLAPIENTRY eglQueryContext(EGLDisplay dpy, EGLContext ctx,
                                              EGLint attribute, EGLint *value)
{
    (void)dpy;
    struct SimEglContext *c = (struct SimEglContext *)ctx;
    if (!c || !value) {
        g_err = EGL_BAD_CONTEXT;
        return EGL_FALSE;
    }
    switch (attribute) {
    case EGL_CONFIG_ID:           *value = c->cfg ? c->cfg->id : 1; break;
    case EGL_CONTEXT_CLIENT_TYPE: *value = EGL_OPENGL_ES_API; break;
    default:                      *value = 0; break;
    }
    g_err = EGL_SUCCESS;
    return EGL_TRUE;
}

EGLAPI EGLContext EGLAPIENTRY eglGetCurrentContext(void)
{
    return (EGLContext)g_cur_ctx;
}

EGLAPI EGLSurface EGLAPIENTRY eglGetCurrentSurface(EGLint readdraw)
{
    (void)readdraw;
    return (EGLSurface)g_cur_surf;
}

EGLAPI EGLDisplay EGLAPIENTRY eglGetCurrentDisplay(void)
{
    return g_cur_ctx ? (EGLDisplay)&g_dpy : EGL_NO_DISPLAY;
}

EGLAPI EGLBoolean EGLAPIENTRY eglWaitClient(void) { return EGL_TRUE; }
EGLAPI EGLBoolean EGLAPIENTRY eglWaitGL(void)     { return EGL_TRUE; }
EGLAPI EGLBoolean EGLAPIENTRY eglWaitNative(EGLint engine) { (void)engine; return EGL_TRUE; }
EGLAPI EGLBoolean EGLAPIENTRY eglReleaseThread(void) { return EGL_TRUE; }
EGLAPI EGLBoolean EGLAPIENTRY eglSurfaceAttrib(EGLDisplay dpy, EGLSurface surface,
                                               EGLint attribute, EGLint value)
{
    (void)dpy; (void)surface; (void)attribute; (void)value;
    return EGL_TRUE;
}

typedef void (*VoidFn)(void);
EGLAPI VoidFn EGLAPIENTRY eglGetProcAddress(const char *procname)
{
    if (!procname) {
        return NULL;
    }
    void *p = sim_gles_get_proc(procname);
    return (VoidFn)(uintptr_t)p;
}
