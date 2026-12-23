/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room libwal_nvidia.so for the unit's iDrive (HmiMain3D): the eleven functions
 * of the window server's client library that it calls, on the simulator's compositor
 * (sim-screen in WAL mode, the window table of guest/nbt/README.md).
 *
 * The library's interface is C++; here its functions carry their linker names, and an
 * object is a plain first argument (the caller allocates one pointer for each class).
 * Signatures and call order are from the calls iDrive makes.
 *
 * wal::WalListener, whose virtual functions iDrive overrides, by slot: 0 connected,
 * 1 window created (id), 2 destroyed (id), 3 size, 4 viewport, 5 visibility changed,
 * 6 visibility realized (id, visible), 7 watchdog, 8 line grabbed, 9 screenshot done.
 * As on the unit they are called from a thread of the library's own.
 */
#include <EGL/egl.h>
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/slog.h>
#include <sys/slogcodes.h>
#include <unistd.h>

#include "sim_gpu_proto.h"

#define WAL_WIDTH  1280
#define WAL_HEIGHT 480

/* QNX Screen, as the simulator's libEGL.so for iDrive holds it (guest/common/libscreen.c). */
typedef void *screen_context_t;
typedef void *screen_window_t;
extern int screen_create_context(screen_context_t *ctx, int flags);
extern int screen_create_window(screen_window_t *win, screen_context_t ctx);
extern int screen_set_window_property_cv(screen_window_t win, int name, int len, const char *value);
extern int screen_set_window_property_iv(screen_window_t win, int name, const int *value);
enum { SCREEN_PROPERTY_BUFFER_SIZE = 5, SCREEN_PROPERTY_FORMAT = 14, SCREEN_PROPERTY_ID_STRING = 20,
       SCREEN_PROPERTY_SIZE = 40, SCREEN_PROPERTY_USAGE = 48, SCREEN_USAGE_OPENGL_ES2 = 1 << 5,
       SCREEN_FORMAT_RGBA8888 = 8 };

typedef struct WalListener {
    void *const *slots;
} WalListener;
enum { SLOT_CONNECTED = 0, SLOT_CREATED = 1, SLOT_REALIZED = 6 };

typedef struct WalOrder { /* wal::WalHmiInterface::OrderTypeDef */
    uint32_t id;
    uint16_t z;
} WalOrder;

typedef struct Event {
    struct Event *next;
    int slot;
    uint32_t id;
    int visible;
} Event;

static WalListener *g_listener;
static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_wake = PTHREAD_COND_INITIALIZER;
static Event *g_first, **g_last = &g_first;

static void say(const char *what, uint32_t id, long value)
{
    (void)slogf(_SLOG_SETCODE(_SLOGC_TEST, 0), _SLOG_INFO, "[wal::libwal] iDrive: %s 0x%x %ld", what, id, value);
}

static int server(void)
{
    static int fd = -1;
    if (fd < 0) {
        fd = open(SIM_GPU_DEV_PATH, O_RDWR);
        if (fd >= 0) {
            (void)fcntl(fd, F_SETFD, FD_CLOEXEC);
        }
    }
    return fd;
}

static int set(uint32_t id, uint32_t what, int32_t value, int32_t value2)
{
    SimDevWalSet req;
    memset(&req, 0, sizeof(req));
    req.id = id;
    req.what = what;
    req.value = value;
    req.value2 = value2;
    return devctl(server(), DCMD_SIM_WAL_SET, &req, sizeof(req), NULL);
}

static void post(int slot, uint32_t id, int visible)
{
    Event *e = (Event *)calloc(1, sizeof(*e));
    if (!e) {
        return;
    }
    e->slot = slot;
    e->id = id;
    e->visible = visible;
    pthread_mutex_lock(&g_lock);
    *g_last = e;
    g_last = &e->next;
    pthread_cond_signal(&g_wake);
    pthread_mutex_unlock(&g_lock);
}

static void *deliver(void *unused)
{
    (void)unused;
    for (;;) {
        pthread_mutex_lock(&g_lock);
        while (!g_first) {
            pthread_cond_wait(&g_wake, &g_lock);
        }
        Event *e = g_first;
        g_first = e->next;
        if (!g_first) {
            g_last = &g_first;
        }
        WalListener *to = g_listener;
        pthread_mutex_unlock(&g_lock);
        if (to && e->slot == SLOT_CONNECTED) {
            ((void (*)(WalListener *))to->slots[e->slot])(to);
        } else if (to && e->slot == SLOT_CREATED) {
            ((void (*)(WalListener *, uint32_t))to->slots[e->slot])(to, e->id);
        } else if (to) {
            ((void (*)(WalListener *, uint32_t, int))to->slots[e->slot])(to, e->id, e->visible);
        }
        free(e);
    }
    return NULL;
}

/* wal::WalHmiInterface: every window, its z, visibility, place and alpha. */

void _ZN3wal15WalHmiInterfaceC1ERNS_11WalListenerE(void **self, WalListener *listener);
void _ZN3wal15WalHmiInterfaceC1ERNS_11WalListenerE(void **self, WalListener *listener)
{
    pthread_t thread;
    *self = NULL;
    g_listener = listener;
    if (pthread_create(&thread, NULL, deliver, NULL) == EOK) {
        pthread_detach(thread);
    }
    post(SLOT_CONNECTED, 0, 0);
}

void _ZN3wal15WalHmiInterfaceD1Ev(void **self);
void _ZN3wal15WalHmiInterfaceD1Ev(void **self)
{
    (void)self;
    pthread_mutex_lock(&g_lock);
    g_listener = NULL;
    pthread_mutex_unlock(&g_lock);
}

int _ZN3wal15WalHmiInterface12processEventEv(void **self);
int _ZN3wal15WalHmiInterface12processEventEv(void **self)
{
    (void)self;
    return 0;
}

int _ZN3wal15WalHmiInterface10setVisibleEmb(void **self, unsigned long id, int visible);
int _ZN3wal15WalHmiInterface10setVisibleEmb(void **self, unsigned long id, int visible)
{
    (void)self;
    visible = (visible & 0xff) != 0;
    say("visible", (uint32_t)id, visible);
    (void)set((uint32_t)id, SIM_WAL_SET_VISIBLE, visible, 0);
    post(SLOT_REALIZED, (uint32_t)id, visible);
    return 0;
}

int _ZN3wal15WalHmiInterface9setZOrderEPKNS0_12OrderTypeDefEm(void **self, const WalOrder *order, unsigned long count);
int _ZN3wal15WalHmiInterface9setZOrderEPKNS0_12OrderTypeDefEm(void **self, const WalOrder *order, unsigned long count)
{
    (void)self;
    for (unsigned long i = 0; order && i < count; ++i) {
        say("z-order", order[i].id, order[i].z);
        (void)set(order[i].id, SIM_WAL_SET_Z, order[i].z, 0);
    }
    return 0;
}

int _ZN3wal15WalHmiInterface24setWindowPositionAndSizeEmmmmm(void **self, unsigned long id, unsigned long x, unsigned long y, unsigned long w, unsigned long h);
int _ZN3wal15WalHmiInterface24setWindowPositionAndSizeEmmmmm(void **self, unsigned long id, unsigned long x, unsigned long y, unsigned long w, unsigned long h)
{
    (void)self; (void)x; (void)y; (void)h;
    say("width", (uint32_t)id, (long)w);
    return 0;
}

int _ZN3wal15WalHmiInterface8setAlphaEmh(void **self, unsigned long id, unsigned alpha);
int _ZN3wal15WalHmiInterface8setAlphaEmh(void **self, unsigned long id, unsigned alpha)
{
    (void)self;
    say("alpha", (uint32_t)id, (long)(alpha & 0xffu));
    return 0;
}

/* wal::WalApplicationInterface: iDrive's own window. */

void _ZN3wal23WalApplicationInterfaceC1Ev(void **self);
void _ZN3wal23WalApplicationInterfaceC1Ev(void **self)
{
    *self = NULL;
}

void _ZN3wal23WalApplicationInterfaceD1Ev(void **self);
void _ZN3wal23WalApplicationInterfaceD1Ev(void **self)
{
    (void)self;
}

int _ZN3wal23WalApplicationInterface10selectZoneEm(void **self, unsigned long zone);
int _ZN3wal23WalApplicationInterface10selectZoneEm(void **self, unsigned long zone)
{
    (void)self; (void)zone;
    return 0;
}

int _ZN3wal23WalApplicationInterface12createWindowEmPvS1_PP8KDWindowPS1_PNS_11WalListenerE(
    void **self, unsigned long id, EGLDisplay display, EGLConfig config, void **window, EGLSurface *surface,
    WalListener *listener);
int _ZN3wal23WalApplicationInterface12createWindowEmPvS1_PP8KDWindowPS1_PNS_11WalListenerE(
    void **self, unsigned long id, EGLDisplay display, EGLConfig config, void **window, EGLSurface *surface,
    WalListener *listener)
{
    static screen_context_t ctx;
    screen_window_t win = NULL;
    const int size[2] = {WAL_WIDTH, WAL_HEIGHT};
    const int usage = SCREEN_USAGE_OPENGL_ES2, format = SCREEN_FORMAT_RGBA8888;
    char name[16];
    (void)self; (void)listener;
    if (!window) {
        return 0;
    }
    *window = NULL;
    snprintf(name, sizeof(name), "0x%lx", id);
    if ((!ctx && screen_create_context(&ctx, 0) != 0) || screen_create_window(&win, ctx) != 0) {
        say("no window", (uint32_t)id, errno);
        return 0;
    }
    (void)screen_set_window_property_cv(win, SCREEN_PROPERTY_ID_STRING, (int)strlen(name), name);
    (void)screen_set_window_property_iv(win, SCREEN_PROPERTY_USAGE, &usage);
    (void)screen_set_window_property_iv(win, SCREEN_PROPERTY_FORMAT, &format);
    (void)screen_set_window_property_iv(win, SCREEN_PROPERTY_SIZE, size);
    (void)screen_set_window_property_iv(win, SCREEN_PROPERTY_BUFFER_SIZE, size);
    *window = win;
    if (surface) {
        *surface = eglCreateWindowSurface(display, config, (EGLNativeWindowType)win, NULL);
        say(*surface ? "window" : "no surface for", (uint32_t)id, WAL_WIDTH);
    }
    post(SLOT_CREATED, (uint32_t)id, 0);
    return 1;
}
