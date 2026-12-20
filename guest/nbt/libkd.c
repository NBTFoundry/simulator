/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room libKD.so for the simulator's original NBT target: the OpenKODE
 * window calls and NVIDIA's desktop calls that NBT Manager and the SDK make
 * (sdk/src/video_kd_api.cpp), on the simulator's compositor. A window is
 * captioned with its WAL id; realized, it is a CPU surface of sim-screen,
 * invisible until WalControl shows it. See sim_kd.h.
 */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "sim_gpu_proto.h"
#include "sim_kd.h"

typedef int32_t KDint;

#define KD_WINDOWPROPERTY_SIZE    0x42
#define KD_WINDOWPROPERTY_CAPTION 0x45
#define KD_DESKTOPPROPERTY_SIZE_NV 0xFC

static int g_desktop_token;

int sim_kd_conf(const char *key, char *value, unsigned size)
{
    FILE *f = fopen(SIM_KD_CONF_PATH, "r");
    char line[160];
    size_t klen = strlen(key);
    int found = 0;
    if (!f) {
        return 0;
    }
    while (!found && fgets(line, sizeof(line), f)) {
        if (!strncmp(line, key, klen) && line[klen] == '=') {
            char *v = line + klen + 1;
            v[strcspn(v, "\r\n")] = 0;
            snprintf(value, size, "%s", v);
            found = 1;
        }
    }
    fclose(f);
    return found;
}

int sim_kd_fault(const char *step)
{
    char value[32];
    if (sim_kd_conf("hang", value, sizeof(value)) && !strcmp(value, step)) {
        for (;;) {
            sleep(3600);
        }
    }
    return sim_kd_conf("fail", value, sizeof(value)) && !strcmp(value, step);
}

static int panel(int32_t *w, int32_t *h)
{
    SimDevInfo info;
    int fd = open(SIM_GPU_DEV_PATH, O_RDWR);
    memset(&info, 0, sizeof(info));
    if (fd < 0) {
        return -1;
    }
    int err = devctl(fd, DCMD_SIM_GET_INFO, &info, sizeof(info), NULL);
    close(fd);
    if (err != EOK || !info.panel_w || !info.panel_h) {
        return -1;
    }
    *w = (int32_t)info.panel_w;
    *h = (int32_t)info.panel_h;
    return 0;
}

KDint kdInitializeNV(void)
{
    return sim_kd_fault("kdinit") ? -1 : 0;
}

void *kdGetDesktopNV(const char *name, void *user)
{
    (void)name;
    (void)user;
    return &g_desktop_token;
}

KDint kdGetDesktopPropertyivNV(void *desktop, KDint name, KDint *value)
{
    int32_t w = 0, h = 0;
    if (desktop != &g_desktop_token || name != KD_DESKTOPPROPERTY_SIZE_NV || !value || panel(&w, &h)) {
        return -1;
    }
    value[0] = w;
    value[1] = h;
    return 0;
}

KDint kdReleaseDesktopNV(void *desktop)
{
    return desktop == &g_desktop_token ? 0 : -1;
}

void *kdCreateWindow(void *display, void *config, void *user)
{
    (void)display;
    (void)config;
    (void)user;
    if (sim_kd_fault("window")) {
        return NULL;
    }
    SimKdWindow *w = (SimKdWindow *)calloc(1, sizeof(*w));
    if (!w) {
        return NULL;
    }
    w->magic = SIM_KD_WINDOW_MAGIC;
    w->fd = -1;
    if (panel(&w->width, &w->height)) {
        w->width = 1280;
        w->height = 480;
    }
    return w;
}

static SimKdWindow *window_of(void *handle)
{
    SimKdWindow *w = (SimKdWindow *)handle;
    return w && w->magic == SIM_KD_WINDOW_MAGIC ? w : NULL;
}

KDint kdSetWindowPropertyiv(void *window, KDint name, const KDint *value)
{
    SimKdWindow *w = window_of(window);
    if (!w || w->native_id || name != KD_WINDOWPROPERTY_SIZE || !value || value[0] <= 0 ||
        value[1] <= 0 || value[0] > 4096 || value[1] > 4096) {
        return -1;
    }
    w->width = value[0];
    w->height = value[1];
    return 0;
}

KDint kdSetWindowPropertycv(void *window, KDint name, const char *value)
{
    SimKdWindow *w = window_of(window);
    char *end = NULL;
    if (!w || w->native_id || name != KD_WINDOWPROPERTY_CAPTION || !value) {
        return -1;
    }
    unsigned long id = strtoul(value, &end, 10);
    if (end == value || *end || !id || id > 0x7ffffffu) {
        return -1;
    }
    w->wal_id = (uint32_t)id;
    return 0;
}

static void release(SimKdWindow *w)
{
    if (w->shm) {
        munmap(w->shm, (size_t)w->width * (size_t)w->height * 4u);
        w->shm = NULL;
    }
    if (w->shm_name[0]) {
        shm_unlink(w->shm_name);
        w->shm_name[0] = 0;
    }
    if (w->fd >= 0) {
        if (w->native_id) {
            SimDevWinId id = {w->native_id, w->wal_id};
            (void)devctl(w->fd, DCMD_SIM_WIN_DESTROY, &id, sizeof(id), NULL);
        }
        close(w->fd);
        w->fd = -1;
    }
    w->native_id = 0;
}

KDint kdRealizeWindow(void *window, void **native)
{
    SimKdWindow *w = window_of(window);
    if (!w || w->native_id || !w->wal_id || !native) {
        return -1;
    }
    const size_t bytes = (size_t)w->width * (size_t)w->height * 4u;
    w->fd = open(SIM_GPU_DEV_PATH, O_RDWR);
    if (w->fd < 0) {
        return -1;
    }
    snprintf(w->shm_name, sizeof(w->shm_name), SIM_GPU_KD_SHM_FMT, (unsigned)getpid(), w->wal_id);
    int shm = shm_open(w->shm_name, O_RDWR | O_CREAT | O_TRUNC, 0600);
    if (shm < 0 || ftruncate(shm, (off_t)bytes) != 0) {
        if (shm >= 0) {
            close(shm);
        }
        release(w);
        return -1;
    }
    void *p = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_SHARED, shm, 0);
    close(shm);
    if (p == MAP_FAILED) {
        release(w);
        return -1;
    }
    w->shm = (uint8_t *)p;
    memset(w->shm, 0, bytes);

    SimDevWinBind bind;
    memset(&bind, 0, sizeof(bind));
    bind.surface_id = w->wal_id;
    bind.owner_pid = (uint32_t)getpid();
    bind.kind = SIM_GPU_KIND_CPU;
    bind.format = SIM_GPU_FMT_RGBX8888;
    bind.width = (uint32_t)w->width;
    bind.height = (uint32_t)w->height;
    bind.stride = (uint32_t)w->width * 4u;
    if (devctl(w->fd, DCMD_SIM_WIN_BIND, &bind, sizeof(bind), NULL) != EOK || !bind.native_id) {
        release(w);
        return -1;
    }
    w->native_id = bind.native_id;
    *native = w;
    return 0;
}

KDint kdDestroyWindow(void *window)
{
    SimKdWindow *w = window_of(window);
    if (!w) {
        return -1;
    }
    release(w);
    w->magic = 0;
    free(w);
    return 0;
}
