/* SPDX-License-Identifier: MPL-2.0 */
#ifndef WL_EGL_WINDOW_H
#define WL_EGL_WINDOW_H

struct wl_proxy;

/* libpvr_wlegl's (wl_egl_window.c), read by libEGL (egl_wayland.c). */
struct wl_egl_window {
    struct wl_proxy *surface;
    int width, height;
    int dx, dy;
    int attached_width, attached_height;
};

#endif
