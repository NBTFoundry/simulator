/* SPDX-License-Identifier: MPL-2.0 */
/* The windows applications hand to EGL (`libpvr_wlegl.so`): wayland-egl's four functions,
 * without the PowerVR driver the unit's own library loads. */
#include <stdlib.h>

#include "wl_egl_window.h"

struct wl_egl_window *wl_egl_window_create(struct wl_proxy *surface, int width, int height)
{
    struct wl_egl_window *w = width > 0 && height > 0 ? calloc(1, sizeof(*w)) : NULL;
    if (w) {
        w->surface = surface;
        w->width = width;
        w->height = height;
    }
    return w;
}

void wl_egl_window_destroy(struct wl_egl_window *w)
{
    free(w);
}

void wl_egl_window_resize(struct wl_egl_window *w, int width, int height, int dx, int dy)
{
    w->width = width;
    w->height = height;
    w->dx = dx;
    w->dy = dy;
}

void wl_egl_window_get_attached_size(struct wl_egl_window *w, int *width, int *height)
{
    if (width) {
        *width = w->attached_width;
    }
    if (height) {
        *height = w->attached_height;
    }
}
