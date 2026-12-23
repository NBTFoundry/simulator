/* SPDX-License-Identifier: MPL-2.0 */
/*
 * libEGL's windows on the EntryNav2: a wl_egl_window (wl_egl_window.c) gets a window of the display server's, which its GL commands go to. The Wayland
 * compositor sees an ordinary wl_shm buffer of the window's size, never drawn to, that
 * only carries the window's number (ScreenTag): it places it, shows it, and sends its
 * frame events, as for any client.
 *
 * Wayland is called through the unit's libwayland-client; what is declared here of it is
 * its public API and protocol.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "screen_client.h"
#include "wl_egl_window.h"

struct wl_event_queue;
struct wl_interface {
    const char *name;
    int version;
};
extern const struct wl_interface wl_registry_interface, wl_shm_interface, wl_shm_pool_interface,
    wl_buffer_interface;
extern struct wl_proxy *wl_proxy_marshal_constructor(struct wl_proxy *, uint32_t, const struct wl_interface *, ...);
extern void wl_proxy_marshal(struct wl_proxy *, uint32_t, ...);
extern int wl_proxy_add_listener(struct wl_proxy *, void (**)(void), void *);
extern void wl_proxy_set_queue(struct wl_proxy *, struct wl_event_queue *);
extern void wl_proxy_destroy(struct wl_proxy *);
extern struct wl_event_queue *wl_display_create_queue(void *);
extern int wl_display_dispatch_queue(void *, struct wl_event_queue *);
extern int wl_display_dispatch_queue_pending(void *, struct wl_event_queue *);
extern int wl_display_prepare_read_queue(void *, struct wl_event_queue *);
extern int wl_display_read_events(void *);
extern void wl_display_cancel_read(void *);
extern int wl_display_get_fd(void *);
extern int wl_display_flush(void *);
extern int wl_display_get_error(void *);

enum { WL_DISPLAY_GET_REGISTRY = 1, WL_REGISTRY_BIND = 0, WL_SHM_CREATE_POOL = 0, WL_POOL_CREATE_BUFFER = 0,
       WL_POOL_DESTROY = 1, WL_BUFFER_DESTROY = 0, WL_SURFACE_ATTACH = 1, WL_SURFACE_DAMAGE = 2,
       WL_SURFACE_COMMIT = 6, WL_SHM_ARGB8888 = 0 };

typedef struct Window {
    struct Window *next;
    struct wl_egl_window *native;
    struct wl_proxy *buffer;
    uint32_t surface_id, native_id;
    int width, height;
} Window;

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static Window *g_windows;
static void *g_display;
static struct wl_event_queue *g_queue;
static struct wl_proxy *g_shm;

static void on_global(void *data, struct wl_proxy *registry, uint32_t name, const char *interface, uint32_t version)
{
    (void)data;
    (void)version;
    if (!g_shm && strcmp(interface, "wl_shm") == 0) {
        g_shm = wl_proxy_marshal_constructor(registry, WL_REGISTRY_BIND, &wl_shm_interface, name, interface, 1u, NULL);
    }
}

static void on_global_remove(void *data, struct wl_proxy *registry, uint32_t name)
{
    (void)data; (void)registry; (void)name;
}

void sim_win_display(void *display)
{
    if (display) {
        g_display = display;
    }
}

/* wl_shm, on a queue of our own: the application's own events stay its own. */
static int get_shm(void)
{
    static const struct { void *global, *remove; } events = {(void *)on_global, (void *)on_global_remove};

    if (g_shm) {
        return 0;
    }
    if (!g_display || !(g_queue = wl_display_create_queue(g_display))) {
        return -1;
    }
    struct wl_proxy *registry =
        wl_proxy_marshal_constructor(g_display, WL_DISPLAY_GET_REGISTRY, &wl_registry_interface, NULL);
    if (!registry) {
        return -1;
    }
    wl_proxy_set_queue(registry, g_queue);
    wl_proxy_add_listener(registry, (void (**)(void))&events, NULL);
    while (!g_shm && wl_display_get_error(g_display) == 0) {
        if (wl_display_dispatch_queue(g_display, g_queue) < 0) {
            return -1;
        }
    }
    return g_shm ? 0 : -1;
}

static struct wl_proxy *make_buffer(uint32_t surface_id, int width, int height)
{
    char name[64];
    const ScreenTag tag = {SCREEN_TAG, surface_id};
    const int bytes = width * height * 4;

    snprintf(name, sizeof(name), "/sim-tag-%d-%u", (int)getpid(), surface_id);
    int fd = shm_open(name, O_RDWR | O_CREAT | O_EXCL, 0600);
    if (fd < 0) {
        return NULL;
    }
    shm_unlink(name);
    struct wl_proxy *buffer = NULL;
    if (ftruncate(fd, bytes) == 0 && pwrite(fd, &tag, sizeof(tag), 0) == (ssize_t)sizeof(tag)) {
        struct wl_proxy *pool =
            wl_proxy_marshal_constructor(g_shm, WL_SHM_CREATE_POOL, &wl_shm_pool_interface, NULL, fd, bytes);
        if (pool) {
            buffer = wl_proxy_marshal_constructor(pool, WL_POOL_CREATE_BUFFER, &wl_buffer_interface, NULL, 0, width,
                                                  height, width * 4, (uint32_t)WL_SHM_ARGB8888);
            wl_proxy_marshal(pool, WL_POOL_DESTROY);
            wl_proxy_destroy(pool);
        }
    }
    close(fd);
    return buffer;
}

static void release(Window *w)
{
    if (w->native_id) {
        ScreenMsg m = {.op = SCREEN_DESTROY, .u.id = {w->native_id, w->surface_id}};
        (void)screen_call(&m, 0);
    }
    if (w->buffer) {
        wl_proxy_marshal(w->buffer, WL_BUFFER_DESTROY);
        wl_proxy_destroy(w->buffer);
    }
    w->native_id = 0;
    w->buffer = NULL;
}

static int make(Window *w)
{
    ScreenMsg m;

    memset(&m, 0, sizeof(m));
    m.op = SCREEN_BIND;
    m.u.bind.owner_pid = (uint32_t)getpid();
    m.u.bind.kind = SIM_GPU_KIND_GL;
    m.u.bind.format = SIM_GPU_FMT_RGBA8888;
    m.u.bind.width = (uint32_t)w->native->width;
    m.u.bind.height = (uint32_t)w->native->height;
    int err = screen_call(&m, 1);
    if (err != 0) {
        fprintf(stderr, "libEGL: no window from the display server: %s\n", strerror(err));
        return -1;
    }
    w->surface_id = m.u.bind.surface_id;
    w->native_id = m.u.bind.native_id;
    w->width = w->native->width;
    w->height = w->native->height;
    w->buffer = get_shm() == 0 ? make_buffer(w->surface_id, w->width, w->height) : NULL;
    if (!w->buffer) {
        fprintf(stderr, "libEGL: no wl_shm buffer for the compositor\n");
        return -1;
    }
    return 0;
}

static Window *find(void *native)
{
    Window *w;
    pthread_mutex_lock(&g_lock);
    for (w = g_windows; w && w->native != native; w = w->next) {
    }
    pthread_mutex_unlock(&g_lock);
    return w;
}

int sim_screen_ensure_gl(void *native, uint32_t *surface_id, uint32_t *native_id, int *width, int *height, int *format)
{
    Window *w = find(native);
    if (!w) {
        w = calloc(1, sizeof(*w));
        if (!w) {
            return -1;
        }
        w->native = native;
        if (make(w) != 0) {
            release(w);
            free(w);
            return -1;
        }
        pthread_mutex_lock(&g_lock);
        w->next = g_windows;
        g_windows = w;
        pthread_mutex_unlock(&g_lock);
    }
    *surface_id = w->surface_id;
    *native_id = w->native_id;
    *width = w->width;
    *height = w->height;
    *format = SIM_GPU_FMT_RGBA8888;
    return 0;
}

int sim_screen_gl_run(void *native, const char *shm_name, uint32_t cmd_bytes, uint32_t is_swap, uint32_t swap_interval,
                      uint32_t *result_bytes, int32_t *status)
{
    Window *w = find(native);
    ScreenMsg m;

    if (!w) {
        return -1;
    }
    memset(&m, 0, sizeof(m));
    m.op = SCREEN_GL_RUN;
    m.u.gl.native_id = w->native_id;
    m.u.gl.surface_id = w->surface_id;
    m.u.gl.cmd_bytes = cmd_bytes;
    m.u.gl.is_swap = is_swap;
    m.u.gl.swap_interval = swap_interval;
    snprintf(m.u.gl.shm_name, sizeof(m.u.gl.shm_name), "%s", shm_name);
    if (screen_call(&m, 1) != 0) {
        return -1;
    }
    *result_bytes = m.u.gl.result_bytes;
    *status = m.u.gl.status;
    return 0;
}

/* What the compositor sent, taken from the connection without waiting: ours is dispatched, the
 * application's stays in its queue. The unit's driver does so too; the compositor cuts off a
 * client whose connection nobody reads. */
static void read_events(void)
{
    if (!g_queue) {
        return;
    }
    if (wl_display_prepare_read_queue(g_display, g_queue) == 0) {
        struct pollfd at = {.fd = wl_display_get_fd(g_display), .events = POLLIN};
        if (poll(&at, 1, 0) > 0) {
            wl_display_read_events(g_display);
        } else {
            wl_display_cancel_read(g_display);
        }
    }
    wl_display_dispatch_queue_pending(g_display, g_queue);
}

/* After a frame: the compositor learns of it, and the caller waits for the panel's next
 * refresh (60 a second) as the unit's driver has it wait. */
void sim_win_swapped(void *native, int interval)
{
    static struct timespec next;
    Window *w = find(native);

    if (!w) {
        return;
    }
    w->native->attached_width = w->width;
    w->native->attached_height = w->height;
    wl_proxy_marshal(w->native->surface, WL_SURFACE_ATTACH, w->buffer, w->native->dx, w->native->dy);
    w->native->dx = w->native->dy = 0;
    wl_proxy_marshal(w->native->surface, WL_SURFACE_DAMAGE, 0, 0, w->width, w->height);
    wl_proxy_marshal(w->native->surface, WL_SURFACE_COMMIT);
    wl_display_flush(g_display);
    read_events();
    if (interval > 0) {
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);
        long long at = next.tv_sec * 1000000000LL + next.tv_nsec, is = now.tv_sec * 1000000000LL + now.tv_nsec;
        if (at > is) {
            clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
        } else {
            at = is;
        }
        at += 16666667LL * interval;
        next.tv_sec = (time_t)(at / 1000000000LL);
        next.tv_nsec = (long)(at % 1000000000LL);
    }
}

void sim_win_gone(void *native)
{
    pthread_mutex_lock(&g_lock);
    for (Window **p = &g_windows; *p; p = &(*p)->next) {
        if ((*p)->native == native) {
            Window *w = *p;
            *p = w->next;
            release(w);
            free(w);
            break;
        }
    }
    pthread_mutex_unlock(&g_lock);
}
