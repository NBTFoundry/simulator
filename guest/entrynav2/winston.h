/* SPDX-License-Identifier: MPL-2.0 */
/*
 * What an output plugin of the EntryNav2's Wayland compositor, winston 0.15.12, shares with
 * it: the layout of its structures and the functions it exports, as facts read from the
 * unit's debug information, and the part of libwayland-server's public API used here.
 * 32-bit only.
 */
#ifndef WINSTON_H
#define WINSTON_H

#include <stdint.h>

#define WINSTON_VERSION "0.15.12 170426"

struct wl_client;
struct wl_resource;
struct wl_display;
struct wl_event_loop;
struct wl_event_source;
struct wl_shm_buffer;
struct wl_list {
    struct wl_list *prev, *next;
};
typedef int32_t wl_fixed_t; /* 24.8 */

extern struct wl_event_loop *wl_display_get_event_loop(struct wl_display *);
extern struct wl_event_source *wl_event_loop_add_timer(struct wl_event_loop *, int (*)(void *), void *);
extern int wl_event_source_timer_update(struct wl_event_source *, int ms);
extern void wl_resource_post_event(struct wl_resource *, uint32_t opcode, ...);
extern int wl_resource_get_version(struct wl_resource *);
extern struct wl_shm_buffer *wl_shm_buffer_get(struct wl_resource *);
extern void *wl_shm_buffer_get_data(struct wl_shm_buffer *);
extern int32_t wl_shm_buffer_get_stride(struct wl_shm_buffer *);

typedef struct Compositor {
    struct wl_display *display;
    /* ... */
} Compositor;

struct OutputCalls;
typedef struct Output {
    struct wl_list link, resources;
    struct wl_display *display;
    void *global;
    void (*bind)(struct wl_resource *);
    int x, y;
    const struct OutputCalls *calls;
    unsigned int id;
    Compositor *compositor;
} Output;

typedef struct Buffer {
    struct wl_list destroy_link;
    void *destroy_notify;
    struct wl_resource *resource; /* the client's wl_buffer */
    Output *output;
    int ref_count;
} Buffer;

typedef struct Surface {
    uint8_t before[32];
    unsigned int width, height;
    uint8_t between[12];
    Buffer *buffer;
    /* ... */
} Surface;

typedef struct View {
    Surface *surface;
    struct wl_list surface_link, link, destroy_signal;
    wl_fixed_t z;
    int cropped;
    wl_fixed_t src_x, src_y, src_width, src_height;
    int transformed;
    struct { wl_fixed_t x, y; } dst[4];
    int transform_dirty;
    double view_to_screen[9], screen_to_view[9];
    unsigned int alpha;
    char *id;
} View;

typedef struct Rect {
    int x1, y1, x2, y2;
} Rect;

typedef struct OutputCalls {
    unsigned int (*get_width)(Output *);
    unsigned int (*get_height)(Output *);
    void (*damage)(Output *, int, int, unsigned int, unsigned int);
    void (*update)(Output *); /* something changed: draw when it can */
    void (*set_background)(Output *, Buffer *);
    Buffer *(*create_buffer)(Output *, unsigned int width, unsigned int height, int shm_format, int);
    Buffer *(*wrap_buffer)(Output *, struct wl_resource *);
    void (*buffer_update)(Buffer *);
    void (*buffer_load)(Buffer *, int, int, int, int, int, int, int, void *);
    void (*buffer_free)(Buffer *);
    unsigned int (*buffer_width)(Buffer *);
    unsigned int (*buffer_height)(Buffer *);
    uint32_t (*buffer_get_pixel)(Buffer *, int, int);
    int (*buffer_has_alpha)(Buffer *);
    void (*buffer_read_pixels)(Buffer *, int, int, int, int, int, void *);
    int (*set_hw_cursor)(Output *, unsigned int, unsigned int, unsigned int, void *);
    int (*move_hw_cursor)(Output *, int, int);
    void (*destroy_hw_cursor)(Output *);
    void (*screenshot)(Output *, struct wl_resource *);
    void (*read_pixels)(Output *, int, int, int, int, int, void *);
    int (*update_pending)(Output *);
} OutputCalls;

typedef struct PluginInfo {
    const char *version, *description, **help;
} PluginInfo;

typedef struct Plugin {
    void (*release)(struct Plugin *);
    char *name;
    struct wl_list link;
    void *handle;
} Plugin;

_Static_assert(sizeof(Output) == 48 && sizeof(Buffer) == 24 && sizeof(View) == 248 &&
               __builtin_offsetof(Surface, buffer) == 52 && sizeof(OutputCalls) == 84, "winston's structures");

extern int wlxs_output_init(Output *, Compositor *, void (*bind)(struct wl_resource *));
extern void wlxs_output_repaint(Output *, void (*draw)(Output *, View *, int x, int y, Surface *));
extern void wlxs_output_post_frames(Output *);
extern void wlxs_compositor_frame_update(Compositor *, Output *);
extern void wlxs_view_get_transformed_bounding_rect(View *, Rect *);

#endif
