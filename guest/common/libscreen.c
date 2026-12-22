/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room QNX Screen 6.5 shared library (`libscreen.so.1`) backed by
 * /dev/sim-screen and POSIX shared memory (/dev/shmem/sim-surf-*).
 */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "sim_gpu_proto.h"

/* Documented QNX Screen 6.5 ABI constants */
enum {
    SCREEN_APPLICATION_CONTEXT = 0,
    SCREEN_APPLICATION_WINDOW = 0,
    SCREEN_PROPERTY_BUFFER_SIZE = 5,
    SCREEN_PROPERTY_DISPLAY = 11,
    SCREEN_PROPERTY_FORMAT = 14,
    SCREEN_PROPERTY_ID_STRING = 20,
    SCREEN_PROPERTY_POINTER = 34,
    SCREEN_PROPERTY_POSITION = 35,
    SCREEN_PROPERTY_RENDER_BUFFERS = 37,
    SCREEN_PROPERTY_SIZE = 40,
    SCREEN_PROPERTY_SOURCE_SIZE = 42,
    SCREEN_PROPERTY_STRIDE = 44,
    SCREEN_PROPERTY_USAGE = 48,
    SCREEN_PROPERTY_VISIBLE = 51,
    SCREEN_PROPERTY_DISPLAY_COUNT = 59,
    SCREEN_PROPERTY_DISPLAYS = 60,
    SCREEN_USAGE_NATIVE = (1 << 0),
    SCREEN_USAGE_WRITE = (1 << 2),
    SCREEN_USAGE_OPENGL_ES2 = (1 << 5),
    SCREEN_FORMAT_RGBA8888 = 8,
    SCREEN_FORMAT_RGBX8888 = 9
};

struct _screen_display {
    int width;
    int height;
};

struct _screen_buffer {
    int width;
    int height;
    int stride;
    int bytes;
    void *pixels;
    char shm_name[SIM_GPU_SHM_MAX];
};

struct _screen_context {
    int dev_fd;
    struct _screen_display disp0;
};

struct _screen_window {
    struct _screen_context *ctx;
    int width;
    int height;
    int buf_w;
    int buf_h;
    int usage;
    int format;
    int visible;
    int pos_x;
    int pos_y;
    uint32_t surface_id;
    uint32_t native_id;
    int bound_kind; /* SIM_GPU_KIND_* */
    int buf_count;
    int render_idx;
    struct _screen_buffer bufs[2];
};

typedef struct _screen_context *screen_context_t;
typedef struct _screen_window *screen_window_t;
typedef struct _screen_buffer *screen_buffer_t;
typedef struct _screen_display *screen_display_t;
typedef struct _screen_event *screen_event_t;

static uint32_t g_win_seq = 1u;

static int query_dev_info(int fd, SimDevInfo *info)
{
    memset(info, 0, sizeof(*info));
    if (fd < 0) {
        info->panel_w = SIM_GPU_PANEL_W;
        info->panel_h = SIM_GPU_PANEL_H;
        return 0;
    }
    int ret = devctl(fd, DCMD_SIM_GET_INFO, info, sizeof(*info), NULL);
    if (ret != EOK || info->panel_w == 0 || info->panel_h == 0) {
        info->panel_w = SIM_GPU_PANEL_W;
        info->panel_h = SIM_GPU_PANEL_H;
    }
    return 0;
}

static void free_window_buffers(screen_window_t win)
{
    for (int i = 0; i < 2; ++i) {
        if (win->bufs[i].pixels) {
            munmap(win->bufs[i].pixels, (size_t)win->bufs[i].bytes);
            win->bufs[i].pixels = NULL;
        }
        if (win->bufs[i].shm_name[0]) {
            shm_unlink(win->bufs[i].shm_name);
            win->bufs[i].shm_name[0] = '\0';
        }
        win->bufs[i].bytes = 0;
    }
    win->buf_count = 0;
    win->render_idx = 0;
}

static int bind_window_server(screen_window_t win, uint32_t kind)
{
    if (!win || !win->ctx || win->ctx->dev_fd < 0) {
        errno = ENODEV;
        return -1;
    }
    int w = win->buf_w > 0 ? win->buf_w : win->width;
    int h = win->buf_h > 0 ? win->buf_h : win->height;
    if (w <= 0 || h <= 0) {
        w = win->ctx->disp0.width;
        h = win->ctx->disp0.height;
    }
    SimDevWinBind req;
    memset(&req, 0, sizeof(req));
    req.surface_id = win->surface_id;
    req.owner_pid = (uint32_t)getpid();
    req.kind = kind;
    req.format = (uint32_t)(win->format ? win->format : SCREEN_FORMAT_RGBX8888);
    req.width = (uint32_t)w;
    req.height = (uint32_t)h;
    req.stride = (uint32_t)(w * 4);
    int ret = devctl(win->ctx->dev_fd, DCMD_SIM_WIN_BIND, &req, sizeof(req), NULL);
    if (ret != EOK) {
        errno = ret;
        return -1;
    }
    win->native_id = req.native_id;
    win->bound_kind = (int)kind;
    return 0;
}

int screen_create_context(screen_context_t *pctx, int flags)
{
    (void)flags;
    if (!pctx) {
        errno = EINVAL;
        return -1;
    }
    struct _screen_context *ctx = (struct _screen_context *)calloc(1, sizeof(*ctx));
    if (!ctx) {
        errno = ENOMEM;
        return -1;
    }
    ctx->dev_fd = open(SIM_GPU_DEV_PATH, O_RDWR);
    if (ctx->dev_fd < 0) {
        int e = errno;
        free(ctx);
        errno = e;
        return -1;
    }
    SimDevInfo info;
    query_dev_info(ctx->dev_fd, &info);
    ctx->disp0.width = (int)info.panel_w;
    ctx->disp0.height = (int)info.panel_h;
    *pctx = ctx;
    return 0;
}

int screen_destroy_context(screen_context_t ctx)
{
    if (!ctx) {
        return 0;
    }
    if (ctx->dev_fd >= 0) {
        close(ctx->dev_fd);
    }
    free(ctx);
    return 0;
}

int screen_get_context_property_iv(screen_context_t ctx, int pname, int *param)
{
    if (!ctx || !param) {
        errno = EINVAL;
        return -1;
    }
    if (pname == SCREEN_PROPERTY_DISPLAY_COUNT) {
        *param = 1;
        return 0;
    }
    errno = EINVAL;
    return -1;
}

int screen_get_context_property_pv(screen_context_t ctx, int pname, void **param)
{
    if (!ctx || !param) {
        errno = EINVAL;
        return -1;
    }
    if (pname == SCREEN_PROPERTY_DISPLAYS) {
        param[0] = &ctx->disp0;
        return 0;
    }
    errno = EINVAL;
    return -1;
}

int screen_get_display_property_iv(screen_display_t disp, int pname, int *param)
{
    if (!disp || !param) {
        errno = EINVAL;
        return -1;
    }
    if (pname == SCREEN_PROPERTY_SIZE) {
        param[0] = disp->width;
        param[1] = disp->height;
        return 0;
    }
    errno = EINVAL;
    return -1;
}

int screen_get_display_property_pv(screen_display_t disp, int pname, void **param)
{
    (void)disp; (void)pname; (void)param;
    errno = ENOTSUP;
    return -1;
}

int screen_create_window_type(screen_window_t *pwin, screen_context_t ctx, int type)
{
    (void)type;
    if (!pwin || !ctx) {
        errno = EINVAL;
        return -1;
    }
    struct _screen_window *win = (struct _screen_window *)calloc(1, sizeof(*win));
    if (!win) {
        errno = ENOMEM;
        return -1;
    }
    win->ctx = ctx;
    win->width = ctx->disp0.width;
    win->height = ctx->disp0.height;
    win->buf_w = ctx->disp0.width;
    win->buf_h = ctx->disp0.height;
    win->format = SCREEN_FORMAT_RGBX8888;
    win->usage = SCREEN_USAGE_WRITE;
    *pwin = win;
    return 0;
}

int screen_create_window(screen_window_t *pwin, screen_context_t ctx)
{
    return screen_create_window_type(pwin, ctx, SCREEN_APPLICATION_WINDOW);
}

int screen_destroy_window(screen_window_t win)
{
    if (!win) {
        return 0;
    }
    if (win->native_id != 0 && win->ctx && win->ctx->dev_fd >= 0) {
        SimDevWinId req;
        req.native_id = win->native_id;
        req.surface_id = win->surface_id;
        (void)devctl(win->ctx->dev_fd, DCMD_SIM_WIN_DESTROY, &req, sizeof(req), NULL);
    }
    free_window_buffers(win);
    free(win);
    return 0;
}

int screen_set_window_property_iv(screen_window_t win, int pname, const int *param)
{
    if (!win || !param) {
        errno = EINVAL;
        return -1;
    }
    switch (pname) {
    case SCREEN_PROPERTY_USAGE:
        win->usage = param[0];
        return 0;
    case SCREEN_PROPERTY_FORMAT:
        win->format = param[0];
        return 0;
    case SCREEN_PROPERTY_SIZE:
        if (param[0] <= 0 || param[1] <= 0 || param[0] > 4096 || param[1] > 4096) {
            errno = EINVAL;
            return -1;
        }
        win->width = param[0];
        win->height = param[1];
        return 0;
    case SCREEN_PROPERTY_BUFFER_SIZE:
        if (param[0] <= 0 || param[1] <= 0 || param[0] > 4096 || param[1] > 4096) {
            errno = EINVAL;
            return -1;
        }
        win->buf_w = param[0];
        win->buf_h = param[1];
        return 0;
    case SCREEN_PROPERTY_SOURCE_SIZE:
        return 0;
    case SCREEN_PROPERTY_POSITION:
        win->pos_x = param[0];
        win->pos_y = param[1];
        return 0;
    case SCREEN_PROPERTY_VISIBLE:
        win->visible = param[0] ? 1 : 0;
        if (win->surface_id != 0 && win->native_id != 0 && win->ctx && win->ctx->dev_fd >= 0) {
            SimDevSurfaceProp prop;
            memset(&prop, 0, sizeof(prop));
            prop.surface_id = win->surface_id;
            prop.visible = (uint32_t)win->visible;
            (void)devctl(win->ctx->dev_fd, DCMD_SIM_WIN_VISIBLE, &prop, sizeof(prop), NULL);
        }
        return 0;
    default:
        return 0;
    }
}

int screen_set_window_property_pv(screen_window_t win, int pname, void **param)
{
    (void)win; (void)pname; (void)param;
    return 0;
}

int screen_set_window_property_cv(screen_window_t win, int pname, int len, const char *param)
{
    if (!win || !param || len < 0) {
        errno = EINVAL;
        return -1;
    }
    if (pname == SCREEN_PROPERTY_ID_STRING) {
        char tmp[32];
        int n = len < (int)sizeof(tmp) - 1 ? len : (int)sizeof(tmp) - 1;
        memcpy(tmp, param, (size_t)n);
        tmp[n] = '\0';
        win->surface_id = (uint32_t)strtoul(tmp, NULL, 0);
    }
    return 0;
}

int screen_get_window_property_iv(screen_window_t win, int pname, int *param)
{
    if (!win || !param) {
        errno = EINVAL;
        return -1;
    }
    switch (pname) {
    case SCREEN_PROPERTY_SIZE:
        param[0] = win->width;
        param[1] = win->height;
        return 0;
    case SCREEN_PROPERTY_BUFFER_SIZE:
        param[0] = win->buf_w;
        param[1] = win->buf_h;
        return 0;
    case SCREEN_PROPERTY_FORMAT:
        param[0] = win->format;
        return 0;
    case SCREEN_PROPERTY_USAGE:
        param[0] = win->usage;
        return 0;
    case SCREEN_PROPERTY_VISIBLE:
        param[0] = win->visible;
        return 0;
    default:
        errno = EINVAL;
        return -1;
    }
}

int screen_get_window_property_pv(screen_window_t win, int pname, void **param)
{
    if (!win || !param) {
        errno = EINVAL;
        return -1;
    }
    if (pname == SCREEN_PROPERTY_RENDER_BUFFERS) {
        if (win->buf_count <= 0) {
            errno = EINVAL;
            return -1;
        }
        param[0] = &win->bufs[win->render_idx];
        if (win->buf_count == 2) {
            param[1] = &win->bufs[1 - win->render_idx];
        }
        return 0;
    }
    errno = EINVAL;
    return -1;
}

int screen_create_window_buffers(screen_window_t win, int count)
{
    if (!win || (count != 1 && count != 2)) {
        errno = EINVAL;
        return -1;
    }
    free_window_buffers(win);

    int w = win->buf_w > 0 ? win->buf_w : win->width;
    int h = win->buf_h > 0 ? win->buf_h : win->height;
    int stride = w * 4;
    size_t bytes = (size_t)stride * (size_t)h;
    if (w <= 0 || h <= 0 || bytes > SIM_GPU_CPU_SLOT_SIZE) {
        errno = EINVAL;
        return -1;
    }

    uint32_t kind = (win->usage & SCREEN_USAGE_OPENGL_ES2) ? SIM_GPU_KIND_GL : SIM_GPU_KIND_CPU;
    if (kind == SIM_GPU_KIND_CPU) {
        uint32_t tag = g_win_seq++;
        for (int i = 0; i < count; ++i) {
            struct _screen_buffer *b = &win->bufs[i];
            snprintf(b->shm_name, sizeof(b->shm_name),
                     "/sim-surf-%d-%u-%d", (int)getpid(), tag, i);
            shm_unlink(b->shm_name);
            int fd = shm_open(b->shm_name, O_RDWR | O_CREAT | O_TRUNC, 0600);
            if (fd < 0) {
                free_window_buffers(win);
                return -1;
            }
            if (ftruncate(fd, (off_t)bytes) != 0) {
                int e = errno;
                close(fd);
                free_window_buffers(win);
                errno = e;
                return -1;
            }
            void *p = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
            close(fd);
            if (p == MAP_FAILED) {
                int e = errno;
                free_window_buffers(win);
                errno = e;
                return -1;
            }
            b->width = w;
            b->height = h;
            b->stride = stride;
            b->bytes = (int)bytes;
            b->pixels = p;
        }
        win->buf_count = count;
        win->render_idx = 0;
    }

    if (bind_window_server(win, kind) != 0) {
        free_window_buffers(win);
        return -1;
    }
    return 0;
}

int screen_get_buffer_property_pv(screen_buffer_t buf, int pname, void **param)
{
    if (!buf || !param) {
        errno = EINVAL;
        return -1;
    }
    if (pname == SCREEN_PROPERTY_POINTER) {
        *param = buf->pixels;
        return 0;
    }
    errno = EINVAL;
    return -1;
}

int screen_get_buffer_property_iv(screen_buffer_t buf, int pname, int *param)
{
    if (!buf || !param) {
        errno = EINVAL;
        return -1;
    }
    switch (pname) {
    case SCREEN_PROPERTY_STRIDE:
        *param = buf->stride;
        return 0;
    case SCREEN_PROPERTY_SIZE:
        /* Manager's ScreenWindow::openBuffers expects total byte size (1 int). */
        *param = buf->bytes;
        return 0;
    case SCREEN_PROPERTY_BUFFER_SIZE:
        param[0] = buf->width;
        param[1] = buf->height;
        return 0;
    default:
        errno = EINVAL;
        return -1;
    }
}

int screen_set_buffer_property_iv(screen_buffer_t buf, int pname, const int *param)
{
    (void)buf; (void)pname; (void)param;
    return 0;
}

/* Pixmaps and buffers made by the client (the unit's iDrive draws decoded video into
 * them): off-screen memory, never shown by the compositor. */
struct _screen_pixmap {
    struct _screen_context *ctx;
    int width;
    int height;
    int format;
    int usage;
    int owns_buffer;
    struct _screen_buffer *buf;
};
typedef struct _screen_pixmap *screen_pixmap_t;

int screen_create_buffer(screen_buffer_t *pbuf)
{
    if (!pbuf) {
        errno = EINVAL;
        return -1;
    }
    *pbuf = (screen_buffer_t)calloc(1, sizeof(struct _screen_buffer));
    return *pbuf ? 0 : -1;
}

int screen_set_buffer_property_pv(screen_buffer_t buf, int pname, void **param)
{
    if (!buf || !param) {
        errno = EINVAL;
        return -1;
    }
    if (pname == SCREEN_PROPERTY_POINTER) {
        buf->pixels = *param;
    }
    return 0;
}

int screen_set_buffer_property_llv(screen_buffer_t buf, int pname, const long long *param)
{
    (void)buf; (void)pname; (void)param; /* physical addresses: none here */
    return 0;
}

int screen_create_pixmap(screen_pixmap_t *ppix, screen_context_t ctx)
{
    if (!ppix || !ctx) {
        errno = EINVAL;
        return -1;
    }
    screen_pixmap_t pix = (screen_pixmap_t)calloc(1, sizeof(*pix));
    if (!pix) {
        return -1;
    }
    pix->ctx = ctx;
    pix->format = SCREEN_FORMAT_RGBX8888;
    *ppix = pix;
    return 0;
}

static void pixmap_drop_buffer(screen_pixmap_t pix)
{
    if (pix->buf && pix->owns_buffer) {
        free(pix->buf->pixels);
        free(pix->buf);
    }
    pix->buf = NULL;
    pix->owns_buffer = 0;
}

int screen_destroy_pixmap(screen_pixmap_t pix)
{
    if (!pix) {
        errno = EINVAL;
        return -1;
    }
    pixmap_drop_buffer(pix);
    free(pix);
    return 0;
}

int screen_set_pixmap_property_iv(screen_pixmap_t pix, int pname, const int *param)
{
    if (!pix || !param) {
        errno = EINVAL;
        return -1;
    }
    switch (pname) {
    case SCREEN_PROPERTY_BUFFER_SIZE:
        pix->width = param[0];
        pix->height = param[1];
        break;
    case SCREEN_PROPERTY_FORMAT:
        pix->format = param[0];
        break;
    case SCREEN_PROPERTY_USAGE:
        pix->usage = param[0];
        break;
    default:
        break;
    }
    return 0;
}

int screen_create_pixmap_buffer(screen_pixmap_t pix)
{
    if (!pix || pix->width <= 0 || pix->height <= 0 || pix->width > 4096 || pix->height > 4096) {
        errno = EINVAL;
        return -1;
    }
    pixmap_drop_buffer(pix);
    struct _screen_buffer *buf = (struct _screen_buffer *)calloc(1, sizeof(*buf));
    if (!buf) {
        return -1;
    }
    buf->width = pix->width;
    buf->height = pix->height;
    buf->stride = pix->width * 4;
    buf->bytes = buf->stride * pix->height;
    buf->pixels = calloc(1, (size_t)buf->bytes);
    if (!buf->pixels) {
        free(buf);
        return -1;
    }
    pix->buf = buf;
    pix->owns_buffer = 1;
    return 0;
}

int screen_attach_pixmap_buffer(screen_pixmap_t pix, screen_buffer_t buf)
{
    if (!pix || !buf) {
        errno = EINVAL;
        return -1;
    }
    pixmap_drop_buffer(pix);
    pix->buf = buf; /* the client's: not freed with the pixmap */
    return 0;
}

int screen_get_pixmap_property_pv(screen_pixmap_t pix, int pname, void **param)
{
    if (!pix || !param) {
        errno = EINVAL;
        return -1;
    }
    if (pname == SCREEN_PROPERTY_RENDER_BUFFERS && pix->buf) {
        *param = pix->buf;
        return 0;
    }
    errno = EINVAL;
    return -1;
}

int screen_post_window(screen_window_t win, screen_buffer_t buf, int count,
                       const int *dirty_rects, int flags)
{
    (void)count; (void)dirty_rects; (void)flags;
    if (!win || !buf || !win->ctx || win->ctx->dev_fd < 0) {
        errno = EINVAL;
        return -1;
    }
    if (win->native_id == 0 || win->bound_kind != SIM_GPU_KIND_CPU) {
        return 0;
    }
    SimDevPost req;
    memset(&req, 0, sizeof(req));
    req.native_id = win->native_id;
    req.width = (uint32_t)buf->width;
    req.height = (uint32_t)buf->height;
    req.stride = (uint32_t)buf->stride;
    req.format = (uint32_t)win->format;
    req.bytes = (uint32_t)buf->bytes;
    strncpy(req.shm_name, buf->shm_name, sizeof(req.shm_name) - 1);
    int ret = devctl(win->ctx->dev_fd, DCMD_SIM_WIN_POST, &req, sizeof(req), NULL);
    if (ret != EOK) {
        errno = ret;
        return -1;
    }
    if (win->buf_count == 2) {
        win->render_idx = 1 - win->render_idx;
    }
    return 0;
}

int screen_flush_context(screen_context_t ctx, int flags)
{
    (void)ctx; (void)flags;
    return 0;
}

/* Events: none here (the controller comes through the MOST service) */
int screen_create_event(screen_event_t *pev)
{
    if (pev) {
        *pev = (screen_event_t)calloc(1, sizeof(void *));
    }
    return 0;
}

int screen_destroy_event(screen_event_t ev)
{
    free(ev);
    return 0;
}

int screen_get_event(screen_context_t ctx, screen_event_t ev, uint64_t timeout)
{
    (void)ctx; (void)ev; (void)timeout;
    errno = ETIMEDOUT;
    return -1;
}

int screen_get_event_property_iv(screen_event_t ev, int pname, int *param)
{
    (void)ev; (void)pname; (void)param;
    errno = ENOTSUP;
    return -1;
}

/* Internal helpers used by clean-room libEGL.so.1 (no circular link dep). */
int sim_screen_ensure_gl(void *vwin, uint32_t *out_surface_id, uint32_t *out_native_id,
                         int *out_w, int *out_h, int *out_format)
{
    screen_window_t win = (screen_window_t)vwin;
    if (!win || !win->ctx) {
        return -1;
    }
    if (win->native_id == 0 || win->bound_kind != SIM_GPU_KIND_GL) {
        free_window_buffers(win);
        if (bind_window_server(win, SIM_GPU_KIND_GL) != 0) {
            return -1;
        }
    }
    if (out_surface_id) *out_surface_id = win->surface_id;
    if (out_native_id) *out_native_id = win->native_id;
    if (out_w) *out_w = win->buf_w > 0 ? win->buf_w : win->width;
    if (out_h) *out_h = win->buf_h > 0 ? win->buf_h : win->height;
    if (out_format) *out_format = win->format;
    return 0;
}

int sim_screen_gl_run(void *vwin, const char *shm_name, uint32_t cmd_bytes,
                      uint32_t is_swap, uint32_t swap_interval,
                      uint32_t *out_res_bytes, int32_t *out_status)
{
    screen_window_t win = (screen_window_t)vwin;
    if (!win || !win->ctx || win->ctx->dev_fd < 0 || !shm_name) {
        return -1;
    }
    SimDevGlRun req;
    memset(&req, 0, sizeof(req));
    req.native_id = win->native_id;
    req.surface_id = win->surface_id;
    req.cmd_bytes = cmd_bytes;
    req.is_swap = is_swap;
    req.swap_interval = swap_interval;
    strncpy(req.shm_name, shm_name, sizeof(req.shm_name) - 1);
    int ret = devctl(win->ctx->dev_fd, DCMD_SIM_GL_RUN, &req, sizeof(req), NULL);
    if (ret != EOK) {
        errno = ret;
        return -1;
    }
    if (out_res_bytes) *out_res_bytes = req.result_bytes;
    if (out_status) *out_status = req.status;
    return req.status == 0 ? 0 : -1;
}
