/* SPDX-License-Identifier: MPL-2.0 */
/*
 * LayerManager client check (`ilm-smoke`): runs the calls the unit's iDrive makes
 * at start through the simulator's libilmClient and prints one line per check.
 * It leaves the display as it found it.
 */
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define LIB "/proc/boot/hmi/libilmClient.gpp.so.1"
#define HMI_LAYER 0x80000000u
#define TEST_LAYER 0x80050000u

static int g_failed = 0;

static void check(int ok, const char *what)
{
    printf("%s %s\n", ok ? "PASS" : "FAIL", what);
    if (!ok) {
        g_failed = 1;
    }
}

static int has(const uint32_t *ids, int n, uint32_t id)
{
    for (int i = 0; i < n; ++i) {
        if (ids[i] == id) {
            return 1;
        }
    }
    return 0;
}

int main(void)
{
    void *lib = dlopen(LIB, RTLD_NOW);
    if (!lib) {
        printf("FAIL load %s: %s\n", LIB, dlerror());
        return 1;
    }
#define FN(ret, name, ...) ret (*name)(__VA_ARGS__) = (ret (*)(__VA_ARGS__))dlsym(lib, #name)
    FN(int, ilm_init, void);
    FN(int, ilm_destroy, void);
    FN(int, ilm_commitChanges, void);
    FN(int, ilm_getLayerIDs, int *, uint32_t **);
    FN(int, ilm_getSurfaceIDsOnLayer, uint32_t, int *, uint32_t **);
    FN(int, ilm_layerCreateWithDimension, uint32_t *, uint32_t, uint32_t);
    FN(int, ilm_layerRemove, uint32_t);
    FN(int, ilm_layerAddSurface, uint32_t, uint32_t);
    FN(int, ilm_layerSetRenderOrder, uint32_t, uint32_t *, int);
    FN(int, ilm_layerGetVisibility, uint32_t, uint32_t *);
    FN(int, ilm_layerSetVisibility, uint32_t, uint32_t);
    FN(int, ilm_layerSetOpacity, uint32_t, double);
    FN(int, ilm_displaySetRenderOrder, uint32_t, uint32_t *, uint32_t);
    FN(int, ilm_getPropertiesOfSurface, uint32_t, void *);
    FN(int, ilm_surfaceSetSourceRectangle, uint32_t, int, int, int, int);
    FN(int, ilm_takeScreenshot, void);
#undef FN

    uint32_t *ids = NULL;
    uint32_t layer = TEST_LAYER, visible = 7u;
    uint32_t order[3];
    int n = 0;
    union {
        struct {
            double opacity;
            uint32_t src[4], buffer[2], dst[4], unit[4], orientation, visibility;
        } p;
        uint8_t raw[160];
    } props;

    check(ilm_init && ilm_init() == 0, "ilm_init");
    check(ilm_getLayerIDs(&n, &ids) == 0 && has(ids, n, HMI_LAYER), "iDrive's layer exists before any client");
    free(ids);
    ids = NULL;
    check(ilm_getSurfaceIDsOnLayer(HMI_LAYER, &n, &ids) == 0 && n == 1 && ids[0] == 256u,
          "iDrive's surface is alone in it");
    free(ids);
    ids = NULL;

    check(ilm_layerCreateWithDimension(&layer, 1440u, 540u) == 0 && layer == TEST_LAYER,
          "a client makes a layer with the id it asks for");
    check(ilm_layerGetVisibility(layer, &visible) == 0 && visible == 0u, "a new layer starts invisible");
    check(ilm_layerSetVisibility(layer, 1u) == 0 && ilm_layerGetVisibility(layer, &visible) == 0 &&
              visible == 1u, "its visibility can be set and read back");
    check(ilm_layerSetOpacity(layer, 0.5) == 0, "its opacity is taken (a double)");
    check(ilm_layerAddSurface(layer, 1024u) == 0 && ilm_layerAddSurface(layer, 1025u) == 0,
          "surfaces are added to it");
    check(ilm_getSurfaceIDsOnLayer(layer, &n, &ids) == 0 && n == 2 && ids[0] == 1024u && ids[1] == 1025u,
          "in the order they were added");
    free(ids);
    ids = NULL;
    order[0] = 1025u;
    order[1] = 1024u;
    check(ilm_layerSetRenderOrder(layer, order, 2) == 0 &&
              ilm_getSurfaceIDsOnLayer(layer, &n, &ids) == 0 && n == 2 && ids[0] == 1025u,
          "its render order is set and read back");
    free(ids);
    ids = NULL;

    order[0] = HMI_LAYER;
    order[1] = layer;
    order[2] = 0x80070000u;
    check(ilm_displaySetRenderOrder(0u, order, 3u) == 0, "the display's layer order is taken");
    check(ilm_layerGetVisibility(0x80070000u, &visible) == 0 && visible == 1u,
          "a layer nobody made is one of the unit's own: there, visible");

    memset(&props, 0xa5, sizeof(props));
    check(ilm_getPropertiesOfSurface(256u, &props) == 0 && props.p.opacity == 1.0 &&
              props.p.buffer[0] == props.p.dst[2] && props.p.dst[2] >= 1280u && props.p.visibility == 1u,
          "iDrive's surface reports its size and visibility");
    check(props.raw[119] != 0xa5 && props.raw[120] == 0xa5, "the properties are 120 bytes, as on the unit");
    check(ilm_getPropertiesOfSurface(4242u, &props) != 0, "an unknown surface is refused");
    check(ilm_surfaceSetSourceRectangle(256u, 0, 0, (int)props.p.buffer[0], (int)props.p.buffer[1]) == 0,
          "a surface's source rectangle is taken");
    check(ilm_takeScreenshot() == 6, "a call that is not served says so");

    /* As found. */
    order[0] = HMI_LAYER;
    check(ilm_displaySetRenderOrder(0u, order, 1u) == 0 && ilm_layerRemove(layer) == 0 &&
              ilm_layerRemove(0x80070000u) == 0, "layers are removed");
    check(ilm_getLayerIDs(&n, &ids) == 0 && n == 1 && ids[0] == HMI_LAYER, "only iDrive's layer is left");
    free(ids);
    check(ilm_commitChanges() == 0 && ilm_destroy() == 0, "ilm_commitChanges, ilm_destroy");

    printf(g_failed ? "ILM-SMOKE FAILED\n" : "ILM-SMOKE OK\n");
    return g_failed;
}
