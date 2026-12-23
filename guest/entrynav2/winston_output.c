/* SPDX-License-Identifier: MPL-2.0 */
/*
 * winston's output in the simulator (`libwlxs-sim-output.so`), in place of the unit's
 * drm-output: everything else of the compositor is the unit's own. It does not draw. At
 * each refresh it walks winston's picture and sends the display server (sim_screen.c) the
 * windows in it: which, where, in which order, how faded. Their pixels are there already;
 * a wl_shm buffer from another client than libEGL is copied there.
 */
#define _GNU_SOURCE
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "screen_client.h"
#include "winston.h"

#define REFRESH_MS 16

typedef struct SimOutput {
    Output base;
    unsigned int width, height;
    struct wl_event_source *timer;
    int pending;
    ScreenLayout sent;
} SimOutput;

typedef struct SimBuffer {
    Buffer base;
    unsigned int width, height;
    int alpha;
    uint32_t surface_id; /* 0: not known yet */
    uint32_t native_id;  /* our own window, for a client that draws in memory */
    int changed;
} SimBuffer;

static ScreenView g_view[SIM_GPU_MAX_SURFACES]; /* back first, as winston draws */
static unsigned int g_views;

static unsigned int get_width(Output *o) { return ((SimOutput *)o)->width; }
static unsigned int get_height(Output *o) { return ((SimOutput *)o)->height; }
static void damage(Output *o, int x, int y, unsigned int w, unsigned int h)
{
    (void)o; (void)x; (void)y; (void)w; (void)h;
}

static void update(Output *o)
{
    SimOutput *s = (SimOutput *)o;
    if (!s->pending) {
        s->pending = 1;
        wl_event_source_timer_update(s->timer, REFRESH_MS);
    }
}

static int update_pending(Output *o) { return ((SimOutput *)o)->pending; }
static void set_background(Output *o, Buffer *b) { (void)o; (void)b; }

static Buffer *create_buffer(Output *o, unsigned int width, unsigned int height, int shm_format, int unused)
{
    SimBuffer *b = calloc(1, sizeof(*b));
    (void)unused;
    if (b) {
        b->base.output = o;
        b->width = width;
        b->height = height;
        b->alpha = shm_format == 0; /* ARGB8888 */
    }
    return b ? &b->base : NULL;
}

/* A buffer that is not wl_shm's: there is no other kind here. */
static Buffer *wrap_buffer(Output *o, struct wl_resource *r) { (void)o; (void)r; return NULL; }
static void buffer_update(Buffer *b) { ((SimBuffer *)b)->changed = 1; }
static void buffer_load(Buffer *b, int x1, int y1, int x2, int y2, int x, int y, int stride, void *pixels)
{
    (void)x1; (void)y1; (void)x2; (void)y2; (void)x; (void)y; (void)stride; (void)pixels;
    ((SimBuffer *)b)->changed = 1;
}

static void buffer_free(Buffer *base)
{
    SimBuffer *b = (SimBuffer *)base;
    if (b->native_id) {
        ScreenMsg m = {.op = SCREEN_DESTROY, .u.id = {b->native_id, b->surface_id}};
        (void)screen_call(&m, 0);
    }
    free(b);
}

static unsigned int buffer_width(Buffer *b) { return ((SimBuffer *)b)->width; }
static unsigned int buffer_height(Buffer *b) { return ((SimBuffer *)b)->height; }
static uint32_t buffer_get_pixel(Buffer *b, int x, int y) { (void)b; (void)x; (void)y; return 0xff000000u; }
static int buffer_has_alpha(Buffer *b) { return ((SimBuffer *)b)->alpha; }
static void buffer_read_pixels(Buffer *b, int x, int y, int w, int h, int stride, void *to)
{
    (void)b; (void)x; (void)y; (void)w;
    memset(to, 0, (size_t)h * (size_t)stride);
}
static int set_hw_cursor(Output *o, unsigned int w, unsigned int h, unsigned int stride, void *pixels)
{
    (void)o; (void)w; (void)h; (void)stride; (void)pixels;
    return -1;
}
static int move_hw_cursor(Output *o, int x, int y) { (void)o; (void)x; (void)y; return -1; }
static void destroy_hw_cursor(Output *o) { (void)o; }
static void screenshot(Output *o, struct wl_resource *to) { (void)o; (void)to; }
static void read_pixels(Output *o, int x, int y, int w, int h, int stride, void *to)
{
    (void)o; (void)x; (void)y; (void)w;
    memset(to, 0, (size_t)h * (size_t)stride);
}

static const OutputCalls kCalls = {
    get_width, get_height, damage, update, set_background, create_buffer, wrap_buffer, buffer_update, buffer_load,
    buffer_free, buffer_width, buffer_height, buffer_get_pixel, buffer_has_alpha, buffer_read_pixels, set_hw_cursor,
    move_hw_cursor, destroy_hw_cursor, screenshot, read_pixels, update_pending,
};

/* The pixels of a client that draws in memory, into a window of our own. */
static void post(SimBuffer *b, const void *pixels, unsigned int stride)
{
    char name[SIM_GPU_SHM_MAX];
    const size_t bytes = (size_t)stride * b->height;
    ScreenMsg m;

    memset(&m, 0, sizeof(m));
    if (!b->native_id) {
        m.op = SCREEN_BIND;
        m.u.bind.owner_pid = (uint32_t)getpid();
        m.u.bind.kind = SIM_GPU_KIND_CPU;
        m.u.bind.format = b->alpha ? SIM_GPU_FMT_RGBA8888 : SIM_GPU_FMT_RGBX8888;
        m.u.bind.width = b->width;
        m.u.bind.height = b->height;
        m.u.bind.stride = stride;
        if (screen_call(&m, 1) != 0) {
            return;
        }
        b->surface_id = m.u.bind.surface_id;
        b->native_id = m.u.bind.native_id;
    }
    snprintf(name, sizeof(name), "/sim-post-%d", (int)getpid());
    int fd = shm_open(name, O_RDWR | O_CREAT | O_TRUNC, 0600);
    if (fd >= 0 && write(fd, pixels, bytes) == (ssize_t)bytes) {
        memset(&m, 0, sizeof(m));
        m.op = SCREEN_POST;
        m.u.post.native_id = b->native_id;
        m.u.post.width = b->width;
        m.u.post.height = b->height;
        m.u.post.stride = stride;
        m.u.post.bytes = (uint32_t)bytes;
        snprintf(m.u.post.shm_name, sizeof(m.u.post.shm_name), "%s", name);
        (void)screen_call(&m, 1);
    }
    if (fd >= 0) {
        close(fd);
        shm_unlink(name);
    }
}

static uint32_t window_of(SimBuffer *b)
{
    struct wl_shm_buffer *shm = b->base.resource ? wl_shm_buffer_get(b->base.resource) : NULL;
    const ScreenTag *tag = shm ? wl_shm_buffer_get_data(shm) : NULL;

    if (tag && !b->native_id && tag->magic == SCREEN_TAG) {
        b->surface_id = tag->surface_id;
    } else if (tag && (b->changed || !b->native_id)) {
        post(b, tag, (unsigned int)wl_shm_buffer_get_stride(shm));
    }
    b->changed = 0;
    return b->surface_id;
}

static void collect(Output *o, View *v, int x, int y, Surface *s)
{
    if (!v || !s || !s->buffer || v->alpha == 0 || g_views >= SIM_GPU_MAX_SURFACES) {
        return;
    }
    SimBuffer *b = (SimBuffer *)s->buffer;
    ScreenView *out = &g_view[g_views];
    /* The view's rectangle, then where its transformation puts that. */
    Rect r = {v->dst[0].x / 256, v->dst[0].y / 256, v->dst[0].x / 256, v->dst[0].y / 256};

    for (int i = 1; i < 4; ++i) {
        const int px = v->dst[i].x / 256, py = v->dst[i].y / 256;
        r.x1 = px < r.x1 ? px : r.x1;
        r.x2 = px > r.x2 ? px : r.x2;
        r.y1 = py < r.y1 ? py : r.y1;
        r.y2 = py > r.y2 ? py : r.y2;
    }
    if (v->transformed) {
        wlxs_view_get_transformed_bounding_rect(v, &r);
    }
    out->surface_id = window_of(b);
    out->fade = 255u - (v->alpha > 255u ? 255u : v->alpha);
    out->src[0] = v->cropped ? v->src_x / 256 : 0;
    out->src[1] = v->cropped ? v->src_y / 256 : 0;
    out->src[2] = v->cropped ? v->src_width / 256 : (int)b->width;
    out->src[3] = v->cropped ? v->src_height / 256 : (int)b->height;
    out->dst[0] = r.x1 - o->x + x;
    out->dst[1] = r.y1 - o->y + y;
    out->dst[2] = r.x2 - r.x1;
    out->dst[3] = r.y2 - r.y1;
    if (out->surface_id && out->dst[2] > 0 && out->dst[3] > 0) {
        ++g_views;
    }
}

static int refresh(void *arg)
{
    SimOutput *s = arg;
    ScreenMsg m;

    s->pending = 0;
    wlxs_compositor_frame_update(s->base.compositor, &s->base);
    g_views = 0;
    wlxs_output_repaint(&s->base, collect);
    memset(&m, 0, sizeof(m));
    m.op = SCREEN_LAYOUT;
    m.u.layout.count = g_views;
    for (unsigned int i = 0; i < g_views; ++i) {
        m.u.layout.view[i] = g_view[g_views - 1 - i];
    }
    if (memcmp(&s->sent, &m.u.layout, sizeof(s->sent)) != 0) {
        s->sent = m.u.layout;
        if (getenv("NBT_SIM_DEBUG")) {
            for (unsigned int i = 0; i < g_views; ++i) {
                const ScreenView *v = &m.u.layout.view[i];
                fprintf(stderr, "sim-output: %u: window %u, %d,%d %dx%d at %d,%d %dx%d, fade %u\n", i, v->surface_id,
                        v->src[0], v->src[1], v->src[2], v->src[3], v->dst[0], v->dst[1], v->dst[2], v->dst[3], v->fade);
            }
        }
        (void)screen_call(&m, 0);
    }
    wlxs_output_post_frames(&s->base);
    return 0;
}

static SimOutput *g_output;

static void bind_output(struct wl_resource *r)
{
    wl_resource_post_event(r, 0, g_output->base.x, g_output->base.y, 220, 82, 0, "NBTFoundry", "simulator", 0);
    wl_resource_post_event(r, 1, 3u, (int)g_output->width, (int)g_output->height, 60000);
    if (wl_resource_get_version(r) >= 2) {
        wl_resource_post_event(r, 2);
    }
}

static void release(Plugin *p) { (void)p; }

__attribute__((visibility("default"))) const PluginInfo wlxs_sim_output_plugin_info = {
    WINSTON_VERSION, "the simulator's output", NULL,
};

__attribute__((visibility("default"))) Plugin *wlxs_sim_output_plugin_init(Compositor *compositor, void *config)
{
    static Plugin plugin = {.release = release};
    const char *panel = getenv("NBT_SIM_PANEL"), *id = getenv("NBT_SIM_OUTPUT");
    SimOutput *s = calloc(1, sizeof(*s));

    (void)config;
    if (!s || !panel || sscanf(panel, "%ux%u", &s->width, &s->height) != 2) {
        fprintf(stderr, "sim-output: no NBT_SIM_PANEL\n");
        return NULL;
    }
    s->base.calls = &kCalls;
    s->base.id = id ? (unsigned int)atoi(id) : 1u;
    s->timer = wl_event_loop_add_timer(wl_display_get_event_loop(compositor->display), refresh, s);
    g_output = s;
    if (!s->timer || !wlxs_output_init(&s->base, compositor, bind_output)) {
        return NULL;
    }
    return &plugin;
}
