/* SPDX-License-Identifier: MPL-2.0 */
/*
 * The EntryNav2's display server (`sim-screen`): what guest/common/sim_screen_srv.c is on
 * the QNX units, without their window managers. The unit has its own, winston, a Wayland
 * compositor: its output (winston_output.c) sends the finished picture here as a list of
 * windows, and libEGL (egl_wayland.c) the GL commands.
 *
 * The window shared with the PC is memory kept from the kernel (simshm=<size>M@<address>).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#include "screen_proto.h"

#define EOK 0
#include "../common/sim_screen_core.c"

#define CLIENTS 32
static struct pollfd g_poll[1 + CLIENTS]; /* 0: the listening socket */
static uint32_t g_next_surface = SCREEN_FIRST_SURFACE;
static int g_owner[SIM_GPU_MAX_SURFACES]; /* the client's descriptor, by surface index */

static int map_window(void)
{
    char line[1024];
    FILE *f = fopen("/proc/cmdline", "r");
    const char *at = NULL;
    unsigned long mb = 0, base = 0;

    if (f && fgets(line, sizeof(line), f)) {
        at = strstr(line, "simshm=");
    }
    if (f) {
        fclose(f);
    }
    if (!at || sscanf(at, "simshm=%luM@%lx", &mb, &base) != 2 || (mb << 20) < SIM_GPU_BAR2_SIZE) {
        fprintf(stderr, "sim-screen: no simshm= on the kernel's command line\n");
        return -1;
    }
    int fd = open("/dev/mem", O_RDWR);
    void *p = fd < 0 ? MAP_FAILED : mmap(NULL, SIM_GPU_BAR2_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, (off_t)base);
    if (p == MAP_FAILED) {
        fprintf(stderr, "sim-screen: the window at %#lx: %s\n", base, strerror(errno));
        return -1;
    }
    close(fd);
    g_bar2 = p;
    return 0;
}

static void composite(void)
{
    mem_barrier();
    (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
}

static int shown(uint32_t surface_id)
{
    for (uint32_t i = 0; i < g_hdr->layer.order_count; ++i) {
        if (g_hdr->layer.order[i] == surface_id) {
            return 1;
        }
    }
    return 0;
}

/* The order's surfaces, front first; none: the standby picture. */
static void set_order(const uint32_t *ids, uint32_t n)
{
    for (uint32_t i = 0; i < SIM_GPU_MAX_SURFACES; ++i) {
        g_hdr->layer.order[i] = i < n ? ids[i] : 0;
    }
    if (n == 0) {
        g_hdr->layer.order[n++] = 256u;
    }
    g_hdr->layer.order_count = n;
}

static int screen_bind(SimDevWinBind *req, int client)
{
    if (req->width == 0 || req->height == 0 || req->width > 4096u || req->height > 4096u ||
        (req->kind != SIM_GPU_KIND_CPU && req->kind != SIM_GPU_KIND_GL)) {
        return EINVAL;
    }
    uint32_t slot = SIM_GPU_NO_SLOT;
    uint32_t id = g_next_surface;
    int idx = alloc_surface_idx(id);
    if (idx < 0) {
        return ENOMEM;
    }
    if (req->kind == SIM_GPU_KIND_CPU) {
        if ((size_t)req->stride * req->height > SIM_GPU_CPU_SLOT_SIZE) {
            return EFBIG;
        }
        if ((slot = alloc_cpu_slot(id)) == SIM_GPU_NO_SLOT) {
            return ENOMEM;
        }
    }
    ++g_next_surface;
    volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
    memset((void *)s, 0, sizeof(*s));
    s->surface_id = req->surface_id = id;
    s->native_id = req->native_id = g_next_native++;
    s->visible = 1u; /* once winston's picture holds it */
    s->format = req->format ? req->format : SIM_GPU_FMT_RGBX8888;
    s->kind = req->kind;
    s->cpu_slot = slot;
    s->buf_w = req->width;
    s->buf_h = req->height;
    s->buf_stride = req->stride ? req->stride : req->width * 4u;
    s->owner_pid = req->owner_pid;
    g_owner[idx] = client;
    mem_barrier();
    int32_t st = 0;
    int rc = req->kind == SIM_GPU_KIND_GL
        ? mailbox_send(SIM_GPU_OP_GL_CREATE_CTX, id, req->width, req->height, s->format, &st, NULL) : 0;
    fprintf(stderr, "sim-screen: window %u of process %u, kind %u, %ux%u%s\n", id, req->owner_pid, req->kind,
            req->width, req->height, rc || st ? ": the PC could not make its context" : "");
    return EOK;
}

static void screen_destroy(int idx)
{
    volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
    uint32_t id = s->surface_id, keep[SIM_GPU_MAX_SURFACES], n = 0;

    if (s->kind == SIM_GPU_KIND_GL) {
        (void)mailbox_send(SIM_GPU_OP_GL_DESTROY_CTX, id, 0, 0, 0, NULL, NULL);
    }
    free_cpu_slot(s->cpu_slot);
    for (uint32_t i = 0; i < g_hdr->layer.order_count; ++i) {
        if (g_hdr->layer.order[i] != id) {
            keep[n++] = g_hdr->layer.order[i];
        }
    }
    int was_shown = shown(id);
    memset((void *)s, 0, sizeof(*s));
    s->cpu_slot = SIM_GPU_NO_SLOT;
    g_owner[idx] = -1;
    if (was_shown) {
        set_order(keep, n);
        composite();
    }
    fprintf(stderr, "sim-screen: window %u is gone\n", id);
}

static int screen_post(const SimDevPost *req)
{
    int idx = find_surface_by_native(req->native_id);
    if (idx < 0 || g_hdr->surfaces[idx].cpu_slot >= SIM_GPU_CPU_SLOTS) {
        return ENOENT;
    }
    volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
    size_t size = 0;
    uint8_t *src = NULL;
    int rc = open_guest_shm(req->shm_name, O_RDONLY, &size, &src);
    if (rc != 0) {
        return -rc;
    }
    if (req->bytes <= size && req->bytes <= SIM_GPU_CPU_SLOT_SIZE) {
        memcpy(cpu_slot_ptr(s->cpu_slot), src, req->bytes);
        s->buf_w = req->width;
        s->buf_h = req->height;
        s->buf_stride = req->stride;
        s->frame_seq++;
    }
    munmap(src, size);
    if (shown(s->surface_id)) {
        composite();
    }
    return EOK;
}

static void screen_layout(const ScreenLayout *req)
{
    uint32_t ids[SIM_GPU_MAX_SURFACES], n = 0;

    for (uint32_t i = 0; i < req->count && i < SIM_GPU_MAX_SURFACES; ++i) {
        const ScreenView *v = &req->view[i];
        int idx = find_surface_idx(v->surface_id);
        if (idx < 0 || v->surface_id == 256u || v->fade >= 255u) {
            continue;
        }
        volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
        s->fade = v->fade;
        s->src_x = v->src[0]; s->src_y = v->src[1]; s->src_w = v->src[2]; s->src_h = v->src[3];
        s->dst_x = v->dst[0]; s->dst_y = v->dst[1]; s->dst_w = v->dst[2]; s->dst_h = v->dst[3];
        ids[n++] = v->surface_id;
    }
    set_order(ids, n);
    composite();
}

/* 1: the request has an answer. */
static int handle(ScreenMsg *m, int client)
{
    switch (m->op) {
    case SCREEN_BIND: m->error = screen_bind(&m->u.bind, client); return 1;
    case SCREEN_DESTROY: {
        int idx = find_surface_by_native(m->u.id.native_id);
        if (idx >= 0 && g_hdr->surfaces[idx].surface_id != 256u) {
            screen_destroy(idx);
        }
        return 0;
    }
    case SCREEN_POST:   m->error = screen_post(&m->u.post); return 1;
    case SCREEN_GL_RUN: m->error = handle_gl_run(&m->u.gl); return 1;
    case SCREEN_LAYOUT: screen_layout(&m->u.layout); return 0;
    case SCREEN_DUMP:   m->error = handle_dump_surface(&m->u.dump); return 1;
    default:            m->error = ENOSYS; return 1;
    }
}

static void client_gone(int slot)
{
    for (int i = 0; i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        if (g_owner[i] == g_poll[slot].fd && g_hdr->surfaces[i].native_id) {
            screen_destroy(i);
        }
    }
    close(g_poll[slot].fd);
    g_poll[slot].fd = -1;
}

static int listen_socket(void)
{
    struct sockaddr_un at = {.sun_family = AF_UNIX, .sun_path = SCREEN_SOCKET};
    int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);

    (void)mkdir("/run/nbt-sim", 0755);
    (void)unlink(SCREEN_SOCKET);
    if (fd < 0 || bind(fd, (struct sockaddr *)&at, sizeof(at)) != 0 || listen(fd, 8) != 0) {
        perror("sim-screen: " SCREEN_SOCKET);
        return -1;
    }
    (void)chmod(SCREEN_SOCKET, 0666);
    return fd;
}

int main(void)
{
    signal(SIGPIPE, SIG_IGN);
    if (map_window() != 0) {
        return 1;
    }
    init_header();
    fill_standby_surface();
    composite();
    for (int i = 0; i <= CLIENTS; ++i) {
        g_poll[i] = (struct pollfd){.fd = -1, .events = POLLIN};
    }
    for (int i = 0; i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        g_owner[i] = -1;
    }
    if ((g_poll[0].fd = listen_socket()) < 0) {
        return 1;
    }
    /* Listening: what is started after this finds it. */
    fprintf(stderr, "sim-screen: ready, %ux%u, the PC's compositor %s\n", g_panel_w, g_panel_h,
            g_hdr->host_ready == SIM_GPU_HOST_MAGIC ? "answers" : "is not there");
    if (daemon(1, 1) != 0) {
        return 1;
    }
    for (;;) {
        if (poll(g_poll, 1 + CLIENTS, -1) < 0) {
            continue;
        }
        if (g_poll[0].revents) {
            int fd = accept4(g_poll[0].fd, NULL, NULL, SOCK_CLOEXEC);
            int slot = 1;
            while (slot <= CLIENTS && g_poll[slot].fd >= 0) {
                ++slot;
            }
            if (slot <= CLIENTS) {
                g_poll[slot].fd = fd;
                g_poll[slot].revents = 0;
            } else if (fd >= 0) {
                close(fd);
            }
        }
        for (int i = 1; i <= CLIENTS; ++i) {
            if (g_poll[i].fd < 0 || !g_poll[i].revents) {
                continue;
            }
            ScreenMsg m;
            memset(&m, 0, sizeof(m));
            ssize_t got = recv(g_poll[i].fd, &m, sizeof(m), 0);
            if (got != (ssize_t)sizeof(m) ||
                (handle(&m, g_poll[i].fd) && send(g_poll[i].fd, &m, sizeof(m), 0) != (ssize_t)sizeof(m))) {
                client_gone(i);
            }
        }
    }
}
