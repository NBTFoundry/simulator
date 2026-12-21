/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room QNX 6.5 display & GPU mailbox server (`sim-screen`) on /dev/sim-screen.
 * Shared across ARMv7 NBT EVO and future x86 Original NBT targets.
 *
 * - Owns PCI 1af4:1110 BAR2 mapping (32 MiB ivshmem-plain) and serializes
 *   all guest processes via a single mutex.
 * - Maintains Layer 0x80000000 state and surface table in BAR2 header.
 * - Installs standby surface 256 (0x100) with a subtle dark pattern.
 * - Shadows /opt/sys/bin/LayerManagerControl -> /proc/boot/sim-lmc via
 *   pathmgr_symlink unless NBT_REAL_LAYERMGR=1.
 * - Degrades gracefully without hanging when host_ready != SIM_GPU_HOST_MAGIC.
 * - NBT_SIM_COMPOSITOR=wal (the original NBT): no LayerManager. Windows are
 *   WAL windows (id, z, visible; a lower z in front, invisible until shown),
 *   the firmware's own are in the table, /dev/WAL exists, changes are written
 *   to the system log as WalServer's notices, and /opt/sys/bin/WalControl is
 *   shadowed by /proc/boot/sim-wal.
 * - The panel's size: the host compositor's, else NBT_SIM_PANEL=WxH.
 */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <hw/pci.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/dispatch.h>
#include <sys/iofunc.h>
#include <sys/mman.h>
#include <sys/neutrino.h>
#include <sys/pathmgr.h>
#include <sys/resmgr.h>
#include <sys/slog.h>
#include <sys/slogcodes.h>
#include <unistd.h>

#include "sim_gpu_proto.h"

#define IVSHMEM_VENDOR 0x1af4u
#define IVSHMEM_DEVICE 0x1110u

/* Match sdk/include/nbt/guest_proto.h arena offsets inside the 16 MiB GL slice */
#define SIM_NBTGL_RESULT_OFF  (64u << 10)
#define SIM_NBTGL_RESULT_SIZE ((6u << 20) - SIM_NBTGL_RESULT_OFF)
#define SIM_NBTGL_CMD_OFF     (6u << 20)
#define SIM_NBTGL_CMD_SIZE    (9u << 20)

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static int g_pci_hdl = -1;
static void *g_pci_dev = NULL;
static uint8_t *g_bar2 = NULL;
static int g_bar2_is_local = 0;
static volatile SimGpuHeader *g_hdr = NULL;
static uint32_t g_slot_owner[SIM_GPU_CPU_SLOTS]; /* surface_id or 0 */
static uint32_t g_next_native = 2u;
static uint32_t g_panel_w = SIM_GPU_PANEL_W;
static uint32_t g_panel_h = SIM_GPU_PANEL_H;

/* WAL mode: the compositor's window table. */
typedef struct WalWindow {
    uint32_t id; /* 0: free */
    int32_t z;
    uint32_t visible;
    uint32_t firmware; /* one of the unit's own: never removed with a client's surface */
    uint32_t serial;   /* creation order, for equal z */
} WalWindow;
static int g_wal = 0;
static WalWindow g_wal_win[SIM_GPU_WAL_MAX];
static uint32_t g_wal_serial = 0;

static inline void mem_barrier(void)
{
    __sync_synchronize();
}

static uint8_t *cpu_slot_ptr(uint32_t slot)
{
    return g_bar2 + SIM_GPU_CPU_BASE_OFF + (size_t)slot * SIM_GPU_CPU_SLOT_SIZE;
}

static uint8_t *gl_arena_ptr(void)
{
    return g_bar2 + SIM_GPU_GL_ARENA_OFF;
}

static int find_surface_idx(uint32_t surface_id)
{
    if (surface_id == 0) {
        return -1;
    }
    for (uint32_t i = 0; i < SIM_GPU_MAX_SURFACES; ++i) {
        if (g_hdr->surfaces[i].surface_id == surface_id) {
            return (int)i;
        }
    }
    return -1;
}

static int find_surface_by_native(uint32_t native_id)
{
    if (native_id == 0) {
        return -1;
    }
    for (uint32_t i = 0; i < SIM_GPU_MAX_SURFACES; ++i) {
        if (g_hdr->surfaces[i].native_id == native_id) {
            return (int)i;
        }
    }
    return -1;
}

static int alloc_surface_idx(uint32_t surface_id)
{
    int idx = find_surface_idx(surface_id);
    if (idx >= 0) {
        return idx;
    }
    for (uint32_t i = 0; i < SIM_GPU_MAX_SURFACES; ++i) {
        if (g_hdr->surfaces[i].surface_id == 0) {
            return (int)i;
        }
    }
    for (uint32_t i = 0; i < SIM_GPU_MAX_SURFACES; ++i) {
        if (g_hdr->surfaces[i].native_id == 0 && g_hdr->surfaces[i].surface_id != 256u) {
            return (int)i;
        }
    }
    return -1;
}

static uint32_t alloc_cpu_slot(uint32_t surface_id)
{
    for (uint32_t i = 0; i < SIM_GPU_CPU_SLOTS; ++i) {
        if (g_slot_owner[i] == surface_id) {
            return i;
        }
    }
    for (uint32_t i = 0; i < SIM_GPU_CPU_SLOTS; ++i) {
        if (g_slot_owner[i] == 0) {
            g_slot_owner[i] = surface_id;
            return i;
        }
    }
    return SIM_GPU_NO_SLOT;
}

static void free_cpu_slot(uint32_t slot)
{
    if (slot < SIM_GPU_CPU_SLOTS) {
        g_slot_owner[slot] = 0;
    }
}

static uint32_t find_temp_readback_slot(void)
{
    for (int i = (int)SIM_GPU_CPU_SLOTS - 1; i >= 0; --i) {
        if (g_slot_owner[i] == 0) {
            return (uint32_t)i;
        }
    }
    return SIM_GPU_NO_SLOT;
}

/* --- LayerManager model --- */

typedef struct IlmLayer {
    uint32_t id; /* 0: free */
    uint32_t w, h;
    uint32_t visible;
    uint32_t opacity; /* per mille */
    int32_t src[4];
    int32_t dst[4];
    uint32_t n;
    uint32_t order[SIM_ILM_MAX_IDS]; /* front first */
} IlmLayer;
static IlmLayer g_ilm[SIM_ILM_MAX_LAYERS];
static uint32_t g_ilm_display[SIM_ILM_MAX_LAYERS]; /* layers, front first */
static uint32_t g_ilm_display_n = 0;
static uint32_t g_ilm_next_id = 0x1000u;

static IlmLayer *ilm_find(uint32_t id)
{
    for (uint32_t i = 0; id != 0 && i < SIM_ILM_MAX_LAYERS; ++i) {
        if (g_ilm[i].id == id) {
            return &g_ilm[i];
        }
    }
    return NULL;
}

static IlmLayer *ilm_add(uint32_t id, uint32_t w, uint32_t h)
{
    for (uint32_t i = 0; i < SIM_ILM_MAX_LAYERS; ++i) {
        IlmLayer *l = &g_ilm[i];
        if (l->id == 0) {
            memset(l, 0, sizeof(*l));
            l->id = id;
            l->w = w;
            l->h = h;
            l->opacity = 1000u;
            l->src[2] = l->dst[2] = (int32_t)w;
            l->src[3] = l->dst[3] = (int32_t)h;
            return l;
        }
    }
    return NULL;
}

/* The header's one order from the display's layers and each layer's surfaces:
 * visible layers only, surfaces that hold pixels only, each surface once. */
static void ilm_flatten(void)
{
    uint32_t out = 0;
    for (uint32_t d = 0; d < g_ilm_display_n; ++d) {
        const IlmLayer *l = ilm_find(g_ilm_display[d]);
        if (!l || !l->visible) {
            continue;
        }
        for (uint32_t i = 0; i < l->n && out < SIM_GPU_MAX_SURFACES; ++i) {
            int idx = find_surface_idx(l->order[i]);
            int seen = 0;
            if (idx < 0 || g_hdr->surfaces[idx].native_id == 0) {
                continue;
            }
            for (uint32_t k = 0; k < out; ++k) {
                if (g_hdr->layer.order[k] == l->order[i]) {
                    seen = 1;
                }
            }
            if (!seen) {
                g_hdr->layer.order[out++] = l->order[i];
            }
        }
    }
    for (uint32_t i = out; i < SIM_GPU_MAX_SURFACES; ++i) {
        g_hdr->layer.order[i] = 0;
    }
    g_hdr->layer.order_count = out;
    mem_barrier();
}

static void ilm_layer_drop(IlmLayer *l, uint32_t surface_id)
{
    uint32_t out = 0;
    for (uint32_t i = 0; i < l->n; ++i) {
        if (l->order[i] != surface_id) {
            l->order[out++] = l->order[i];
        }
    }
    l->n = out;
}

/* The unit's state before any client: iDrive's layer, alone on the display,
 * with iDrive's surface alone in it. */
static void ilm_init_default(void)
{
    memset(g_ilm, 0, sizeof(g_ilm));
    IlmLayer *l = ilm_add(SIM_GPU_HMI_LAYER_ID, g_panel_w, g_panel_h);
    l->visible = 1u;
    l->n = 1u;
    l->order[0] = 256u;
    g_ilm_display_n = 1u;
    g_ilm_display[0] = SIM_GPU_HMI_LAYER_ID;
}

static void layer_remove_surface(uint32_t surface_id)
{
    if (g_wal) {
        uint32_t out = 0;
        uint32_t n = g_hdr->layer.order_count;
        if (n > SIM_GPU_MAX_SURFACES) {
            n = SIM_GPU_MAX_SURFACES;
        }
        for (uint32_t i = 0; i < n; ++i) {
            if (g_hdr->layer.order[i] != surface_id) {
                g_hdr->layer.order[out++] = g_hdr->layer.order[i];
            }
        }
        for (uint32_t i = out; i < SIM_GPU_MAX_SURFACES; ++i) {
            g_hdr->layer.order[i] = 0;
        }
        g_hdr->layer.order_count = out;
        return;
    }
    for (uint32_t i = 0; i < SIM_ILM_MAX_LAYERS; ++i) {
        if (g_ilm[i].id) {
            ilm_layer_drop(&g_ilm[i], surface_id);
        }
    }
    ilm_flatten();
}

static void gl_arenas_forget(void);

/* Send synchronous mailbox command to host nbt-sim-gpu. Caller holds g_lock. */
static int mailbox_send(uint32_t op, uint32_t arg0, uint32_t arg1,
                        uint32_t arg2, uint32_t arg3,
                        int32_t *out_status, uint32_t *out_result)
{
    if (out_status) {
        *out_status = 0;
    }
    if (out_result) {
        *out_result = 0;
    }
    if (g_bar2_is_local || g_hdr->host_ready != SIM_GPU_HOST_MAGIC) {
        return 0; /* Degrade gracefully when running without host GPU daemon */
    }
    if (op == SIM_GPU_OP_GL_CREATE_CTX || op == SIM_GPU_OP_GL_DESTROY_CTX) {
        gl_arenas_forget();
    }
    volatile SimGpuMailbox *mb = &g_hdr->mailbox;
    uint32_t next_seq = mb->ack_seq + 1u;
    if (next_seq == 0) {
        next_seq = 1u;
    }
    mb->op = op;
    mb->arg0 = arg0;
    mb->arg1 = arg1;
    mb->arg2 = arg2;
    mb->arg3 = arg3;
    mb->status = 0;
    mb->result = 0;
    mem_barrier();
    mb->req_seq = next_seq;
    mem_barrier();

    for (unsigned i = 0; i < 25000u; ++i) {
        if (mb->ack_seq == next_seq) {
            mem_barrier();
            if (out_status) {
                *out_status = mb->status;
            }
            if (out_result) {
                *out_result = mb->result;
            }
            return 0;
        }
        if (g_hdr->host_ready != SIM_GPU_HOST_MAGIC) {
            return -ENODEV;
        }
        if (i < 100u) {
            sched_yield();
        } else {
            usleep(200);
        }
    }
    fprintf(stderr, "sim-screen: mailbox timeout op=%u seq=%u\n", op, next_seq);
    return -ETIMEDOUT;
}

static uint32_t ilm_take_ids(uint32_t *dst, const SimDevIlm *req)
{
    uint32_t n = req->n > SIM_ILM_MAX_IDS ? SIM_ILM_MAX_IDS : req->n;
    for (uint32_t i = 0; i < n; ++i) {
        dst[i] = req->ids[i];
    }
    return n;
}

static int handle_ilm(SimDevIlm *req)
{
    IlmLayer *l = ilm_find(req->id);
    int change = 0;

    if (g_wal) {
        return ENOTSUP;
    }
    switch (req->op) {
    case SIM_ILM_LAYER_CREATE:
        if (req->id == 0) {
            while (ilm_find(g_ilm_next_id)) {
                ++g_ilm_next_id;
            }
            req->id = g_ilm_next_id++;
            l = NULL;
        }
        if (!l && !(l = ilm_add(req->id, (uint32_t)req->a[0], (uint32_t)req->a[1]))) {
            return ENOMEM;
        }
        return EOK; /* an existing one stays as it is */
    case SIM_ILM_LAYER_LIST:
        req->n = 0;
        for (uint32_t i = 0; i < SIM_ILM_MAX_LAYERS; ++i) {
            if (g_ilm[i].id) {
                req->ids[req->n++] = g_ilm[i].id;
            }
        }
        return EOK;
    case SIM_ILM_DISPLAY_SET_ORDER:
        g_ilm_display_n = ilm_take_ids(g_ilm_display, req);
        change = 1;
        break;
    case SIM_ILM_DISPLAY_GET_ORDER:
        req->n = g_ilm_display_n;
        for (uint32_t i = 0; i < g_ilm_display_n; ++i) {
            req->ids[i] = g_ilm_display[i];
        }
        return EOK;
    case SIM_ILM_SURFACE_LIST:
        req->n = 0;
        for (uint32_t i = 0; i < SIM_GPU_MAX_SURFACES; ++i) {
            if (g_hdr->surfaces[i].surface_id && g_hdr->surfaces[i].native_id) {
                req->ids[req->n++] = g_hdr->surfaces[i].surface_id;
            }
        }
        return EOK;
    case SIM_ILM_SURFACE_GET: {
        int idx = find_surface_idx(req->id);
        if (idx < 0 || g_hdr->surfaces[idx].native_id == 0) {
            return ENOENT;
        }
        volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
        memset(req->a, 0, sizeof(req->a));
        req->a[SIM_ILM_S_VISIBLE] = (int32_t)s->visible;
        req->a[SIM_ILM_S_BUF_W] = (int32_t)s->buf_w;
        req->a[SIM_ILM_S_BUF_H] = (int32_t)s->buf_h;
        req->a[SIM_ILM_S_SRC_X] = s->src_x; req->a[SIM_ILM_S_SRC_Y] = s->src_y;
        req->a[SIM_ILM_S_SRC_W] = s->src_w; req->a[SIM_ILM_S_SRC_H] = s->src_h;
        req->a[SIM_ILM_S_DST_X] = s->dst_x; req->a[SIM_ILM_S_DST_Y] = s->dst_y;
        req->a[SIM_ILM_S_DST_W] = s->dst_w; req->a[SIM_ILM_S_DST_H] = s->dst_h;
        req->a[SIM_ILM_S_FORMAT] = (int32_t)s->format;
        req->a[SIM_ILM_S_NATIVE] = (int32_t)s->native_id;
        req->a[SIM_ILM_S_PID] = (int32_t)s->owner_pid;
        req->a[SIM_ILM_S_FRAMES] = (int32_t)s->frame_seq;
        return EOK;
    }
    default:
        break;
    }

    if (!change) {
        if (!l) {
            /* One of the unit's configured layers: there before any client. */
            if (req->op == SIM_ILM_LAYER_REMOVE || req->id == 0 ||
                !(l = ilm_add(req->id, g_panel_w, g_panel_h))) {
                return ENOENT;
            }
            l->visible = 1u;
        }
        switch (req->op) {
        case SIM_ILM_LAYER_REMOVE: {
            uint32_t out = 0;
            for (uint32_t i = 0; i < g_ilm_display_n; ++i) {
                if (g_ilm_display[i] != l->id) {
                    g_ilm_display[out++] = g_ilm_display[i];
                }
            }
            g_ilm_display_n = out;
            l->id = 0;
            break;
        }
        case SIM_ILM_LAYER_GET:
            memset(req->a, 0, sizeof(req->a));
            req->a[SIM_ILM_L_W] = (int32_t)l->w;
            req->a[SIM_ILM_L_H] = (int32_t)l->h;
            req->a[SIM_ILM_L_VISIBLE] = (int32_t)l->visible;
            req->a[SIM_ILM_L_OPACITY] = (int32_t)l->opacity;
            for (int i = 0; i < 4; ++i) {
                req->a[SIM_ILM_L_SRC_X + i] = l->src[i];
                req->a[SIM_ILM_L_DST_X + i] = l->dst[i];
            }
            return EOK;
        case SIM_ILM_LAYER_SET_VISIBLE:
            l->visible = req->a[0] ? 1u : 0u;
            break;
        case SIM_ILM_LAYER_SET_OPACITY:
            l->opacity = (uint32_t)req->a[0];
            return EOK;
        case SIM_ILM_LAYER_SET_SRC:
        case SIM_ILM_LAYER_SET_DST:
            for (int i = 0; i < 4; ++i) {
                (req->op == SIM_ILM_LAYER_SET_SRC ? l->src : l->dst)[i] = req->a[i];
            }
            return EOK;
        case SIM_ILM_LAYER_SET_ORDER:
            l->n = ilm_take_ids(l->order, req);
            break;
        case SIM_ILM_LAYER_GET_ORDER:
            req->n = l->n;
            for (uint32_t i = 0; i < l->n; ++i) {
                req->ids[i] = l->order[i];
            }
            return EOK;
        case SIM_ILM_LAYER_ADD_SURFACE:
            ilm_layer_drop(l, (uint32_t)req->a[0]);
            if (l->n >= SIM_ILM_MAX_IDS) {
                return ENOMEM;
            }
            l->order[l->n++] = (uint32_t)req->a[0];
            break;
        case SIM_ILM_LAYER_DEL_SURFACE:
            ilm_layer_drop(l, (uint32_t)req->a[0]);
            break;
        default:
            return ENOSYS;
        }
    }
    ilm_flatten();
    (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
    return EOK;
}

static void fill_standby_surface(void)
{
    const uint32_t w = g_panel_w;
    const uint32_t h = g_panel_h;
    const uint32_t stride = w * 4u;
    uint32_t slot = alloc_cpu_slot(256u);
    if (slot == SIM_GPU_NO_SLOT) {
        return;
    }
    uint8_t *px = cpu_slot_ptr(slot);
    /* Subtle dark slate-blue standby pattern in QNX BGRX8888 byte order. */
    for (uint32_t y = 0; y < h; ++y) {
        uint8_t *row = px + (size_t)y * stride;
        uint8_t grad = (uint8_t)(16u + (y * 28u) / h);
        uint8_t scan = (y % 4u == 0u) ? 4u : 0u;
        for (uint32_t x = 0; x < w; ++x) {
            uint8_t b = (uint8_t)(grad + 24u + scan);
            uint8_t g = (uint8_t)(grad + 10u + scan);
            uint8_t r = (uint8_t)(grad + scan);
            /* Subtle centered horizon bar & frame border */
            if (x < 4u || x >= w - 4u || y < 4u || y >= h - 4u) {
                b = 90u; g = 75u; r = 35u;
            } else if (y >= h / 2u - 2u && y <= h / 2u + 2u && x >= w / 4u && x < (w * 3u) / 4u) {
                b = 140u; g = 110u; r = 40u;
            }
            row[x * 4u + 0u] = b;
            row[x * 4u + 1u] = g;
            row[x * 4u + 2u] = r;
            row[x * 4u + 3u] = 0xffu;
        }
    }
    volatile SimGpuSurface *s = &g_hdr->surfaces[0];
    s->surface_id = 256u;
    s->native_id = 1u;
    s->visible = 1u;
    s->format = SIM_GPU_FMT_RGBX8888;
    s->kind = SIM_GPU_KIND_CPU;
    s->cpu_slot = slot;
    s->buf_w = w;
    s->buf_h = h;
    s->buf_stride = stride;
    s->src_x = 0; s->src_y = 0; s->src_w = (int32_t)w; s->src_h = (int32_t)h;
    s->dst_x = 0; s->dst_y = 0; s->dst_w = (int32_t)w; s->dst_h = (int32_t)h;
    s->frame_seq = 1u;
    s->fbo_id = 0;
    s->owner_pid = (uint32_t)getpid();

    g_hdr->layer.layer_id = SIM_GPU_HMI_LAYER_ID;
    g_hdr->layer.order_count = 1u;
    g_hdr->layer.order[0] = 256u;
}

/* --- WAL mode --- */

static void wal_notice(const char *fmt, ...)
{
    char text[200];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(text, sizeof(text), fmt, ap);
    va_end(ap);
    (void)slogf(_SLOG_SETCODE(_SLOGC_TEST, 0), _SLOG_INFO, "%s", text);
}

static const char *wal_name(uint32_t id)
{
    switch (id) {
    case 0x100u: return "HMI";
    case 0x201u: return "MAPVIEWER";
    case 0x400u: return "EARLYVIDEO";
    case 0x41cu: return "VIDEO";
    case 0x41du: return "VIDEO_REAR";
    default: return "CLIENT";
    }
}

static WalWindow *wal_find(uint32_t id)
{
    for (uint32_t i = 0; id && i < SIM_GPU_WAL_MAX; ++i) {
        if (g_wal_win[i].id == id) {
            return &g_wal_win[i];
        }
    }
    return NULL;
}

static WalWindow *wal_add(uint32_t id, int32_t z, uint32_t visible, uint32_t firmware)
{
    WalWindow *w = wal_find(id);
    for (uint32_t i = 0; !w && i < SIM_GPU_WAL_MAX; ++i) {
        if (g_wal_win[i].id == 0) {
            w = &g_wal_win[i];
            w->id = id;
            w->serial = ++g_wal_serial;
            w->firmware = firmware;
            w->z = z;
            w->visible = visible;
        }
    }
    return w;
}

/* The layer's order and each surface's visibility from the table: a lower z in
 * front, the newer window in front of an older one with the same z. */
static void wal_sync(void)
{
    WalWindow *sorted[SIM_GPU_WAL_MAX];
    uint32_t n = 0;
    for (uint32_t i = 0; i < SIM_GPU_WAL_MAX; ++i) {
        WalWindow *w = &g_wal_win[i];
        int idx = w->id ? find_surface_idx(w->id) : -1;
        if (idx < 0 || g_hdr->surfaces[idx].native_id == 0) {
            continue;
        }
        g_hdr->surfaces[idx].visible = w->visible;
        uint32_t at = n++;
        while (at > 0 && (sorted[at - 1]->z > w->z ||
                          (sorted[at - 1]->z == w->z && sorted[at - 1]->serial < w->serial))) {
            sorted[at] = sorted[at - 1];
            --at;
        }
        sorted[at] = w;
    }
    for (uint32_t i = 0; i < SIM_GPU_MAX_SURFACES; ++i) {
        g_hdr->layer.order[i] = i < n ? sorted[i]->id : 0;
    }
    g_hdr->layer.order_count = n > SIM_GPU_MAX_SURFACES ? SIM_GPU_MAX_SURFACES : n;
    mem_barrier();
    (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
}

static void wal_init(void)
{
    /* The firmware's windows that the manager looks at (its docs/original-nbt.md,
     * "Display"). Their z on a unit is not known: these leave room between the
     * videos and iDrive; `sim-wal sim window` changes them for a test. */
    (void)wal_add(0x400u, 1, 0, 1);
    (void)wal_add(0x41du, 2, 0, 1);
    (void)wal_add(0x41cu, 3, 0, 1);
    (void)wal_add(SIM_GPU_WAL_HMI, 5, 1, 1);
    wal_sync();
}

static int wal_set_z(uint32_t id, int32_t z)
{
    WalWindow *w = wal_find(id);
    if (!w) {
        return ENOENT;
    }
    if (w->z != z) {
        wal_notice("[wal::WalServerInterface::processEventChanged:%d] zorder changed %u: %d => %d",
                   __LINE__, id, (int)w->z, (int)z);
        w->z = z;
        wal_sync();
    }
    return EOK;
}

static int wal_set_visible(uint32_t id, uint32_t visible)
{
    WalWindow *w = wal_find(id);
    if (!w) {
        return ENOENT;
    }
    visible = visible ? 1u : 0u;
    if (w->visible != visible) {
        wal_notice("[wal::WalServerInterface::processEventChanged:%d] visibility changed %u=%s: %u => %u",
                   __LINE__, id, wal_name(id), w->visible, visible);
        w->visible = visible;
        wal_sync();
    }
    return EOK;
}

static int wal_create(uint32_t id, int32_t z, uint32_t visible, uint32_t firmware)
{
    if (wal_find(id)) {
        return EOK;
    }
    if (!wal_add(id, z, visible ? 1u : 0u, firmware)) {
        return ENOMEM;
    }
    wal_notice("[wal::WalServerInterface::processEventChanged:%d] NEW WINDOW DATA: %u@(0,0) %ux%u",
               __LINE__, id, g_panel_w, g_panel_h);
    wal_sync();
    return EOK;
}

static void wal_destroy(uint32_t id)
{
    WalWindow *w = wal_find(id);
    if (w) {
        memset(w, 0, sizeof(*w));
        wal_notice("[wal::WalServer] Window %u == 0x%x destroyed.", id, id);
        wal_sync();
    }
}

static int handle_wal_set(const SimDevWalSet *req)
{
    if (!g_wal) {
        return ENOTSUP;
    }
    switch (req->what) {
    case SIM_WAL_SET_Z:
        return wal_set_z(req->id, req->value);
    case SIM_WAL_SET_VISIBLE:
        return wal_set_visible(req->id, req->value ? 1u : 0u);
    case SIM_WAL_CREATE:
        return req->id ? wal_create(req->id, req->value, req->value2 ? 1u : 0u, 1) : EINVAL;
    case SIM_WAL_DESTROY:
        if (find_surface_idx(req->id) >= 0 && req->id != SIM_GPU_WAL_HMI) {
            return EBUSY; /* a client's: it goes with its surface */
        }
        wal_destroy(req->id);
        return EOK;
    case SIM_WAL_WAKE:
        wal_notice("[wal::WalServerInterface::processEventChanged:%d] wake up", __LINE__);
        return EOK;
    default:
        return EINVAL;
    }
}

static int init_backing_memory(void)
{
    if (ThreadCtl(_NTO_TCTL_IO, 0) != -1) {
        g_pci_hdl = pci_attach(0);
        if (g_pci_hdl != -1) {
            unsigned bus = 0, devfunc = 0;
            if (pci_find_device(IVSHMEM_DEVICE, IVSHMEM_VENDOR, 0, &bus, &devfunc) == PCI_SUCCESS) {
                struct pci_dev_info info;
                memset(&info, 0, sizeof(info));
                info.BusNumber = (uint8_t)bus;
                info.DevFunc = (uint8_t)devfunc;
                g_pci_dev = pci_attach_device(
                    NULL, PCI_SHARE | PCI_SEARCH_BUSDEV | PCI_INIT_ALL | PCI_MASTER_ENABLE, 0, &info);
                if (g_pci_dev) {
                    uint64_t bar2 = info.CpuBaseAddress[2] & ~0xfULL;
                    uint32_t sz2 = info.BaseAddressSize[2];
                    if (bar2 != 0 && sz2 >= SIM_GPU_BAR2_SIZE) {
                        void *p = mmap_device_memory(
                            NULL, SIM_GPU_BAR2_SIZE, PROT_READ | PROT_WRITE, 0, bar2);
                        if (p != MAP_FAILED) {
                            g_bar2 = (uint8_t *)p;
                            g_bar2_is_local = 0;
                            fprintf(stderr, "sim-screen: mapped BAR2 0x%llx (%u MiB)\n",
                                    (unsigned long long)bar2, sz2 >> 20);
                        } else {
                            perror("sim-screen: mmap_device_memory");
                        }
                    } else {
                        fprintf(stderr, "sim-screen: BAR2 too small (0x%llx, %u bytes)\n",
                                (unsigned long long)bar2, sz2);
                    }
                }
            }
        }
    }
    if (!g_bar2) {
        fprintf(stderr, "sim-screen: ivshmem unavailable; using local fallback buffer\n");
        g_bar2 = (uint8_t *)calloc(1, SIM_GPU_CPU_BASE_OFF + SIM_GPU_CPU_SLOT_SIZE);
        if (!g_bar2) {
            return -1;
        }
        g_bar2_is_local = 1;
    }

    g_hdr = (volatile SimGpuHeader *)(g_bar2 + SIM_GPU_HDR_OFF);
    /* Preserve host_ready and mailbox seq counters; reset layout cleanly. */
    uint32_t saved_ready = g_hdr->host_ready;
    uint32_t saved_ack = g_hdr->mailbox.ack_seq;
    memset((void *)&g_hdr->layer, 0, sizeof(g_hdr->layer));
    memset((void *)g_hdr->surfaces, 0, sizeof(g_hdr->surfaces));
    g_hdr->magic = SIM_GPU_MAGIC;
    g_hdr->version = SIM_GPU_VERSION;
    g_hdr->host_ready = saved_ready;
    /* The host compositor's panel when it is there (it wrote it before the guest
     * started), else NBT_SIM_PANEL=WxH, else NBT Evo's. */
    uint32_t host_w = g_hdr->panel_w, host_h = g_hdr->panel_h;
    const char *panel = getenv("NBT_SIM_PANEL");
    unsigned env_w = 0, env_h = 0;
    if (!g_bar2_is_local && saved_ready == SIM_GPU_HOST_MAGIC && host_w >= 320u && host_h >= 200u &&
        (size_t)host_w * host_h * 4u <= SIM_GPU_CPU_SLOT_SIZE) {
        g_panel_w = host_w;
        g_panel_h = host_h;
    } else if (panel && sscanf(panel, "%ux%u", &env_w, &env_h) == 2 && env_w >= 320u && env_h >= 200u &&
               (size_t)env_w * env_h * 4u <= SIM_GPU_CPU_SLOT_SIZE) {
        g_panel_w = env_w;
        g_panel_h = env_h;
    }
    g_hdr->panel_w = g_panel_w;
    g_hdr->panel_h = g_panel_h;
    g_hdr->guest_ready = 1u;
    g_hdr->mailbox.req_seq = saved_ack;
    g_hdr->mailbox.ack_seq = saved_ack;
    mem_barrier();

    fill_standby_surface();
    ilm_init_default();
    mem_barrier();
    if (g_wal) {
        wal_init();
    } else {
        (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
    }
    return 0;
}

static int open_guest_shm(const char *name, int flags, size_t *out_size, uint8_t **out_ptr)
{
    if (!name || name[0] != '/' || strlen(name) >= SIM_GPU_SHM_MAX) {
        return -EINVAL;
    }
    int fd = shm_open(name, flags, 0600);
    if (fd < 0) {
        return -errno;
    }
    struct stat st;
    if (fstat(fd, &st) != 0) {
        int e = -errno;
        close(fd);
        return e;
    }
    if (st.st_size <= 0) {
        close(fd);
        return -EINVAL;
    }
    int prot = ((flags & O_ACCMODE) == O_RDONLY) ? PROT_READ : (PROT_READ | PROT_WRITE);
    void *p = mmap(NULL, (size_t)st.st_size, prot, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) {
        return -errno;
    }
    *out_size = (size_t)st.st_size;
    *out_ptr = (uint8_t *)p;
    return 0;
}

static int handle_win_bind(SimDevWinBind *req)
{
    if (req->width == 0 || req->height == 0 || req->width > 4096u || req->height > 4096u) {
        return EINVAL;
    }
    if (req->kind != SIM_GPU_KIND_CPU && req->kind != SIM_GPU_KIND_GL) {
        return EINVAL;
    }
    if (req->surface_id == 0) {
        /* Unregistered offscreen/anonymous window */
        req->native_id = g_next_native++;
        return EOK;
    }

    int idx = alloc_surface_idx(req->surface_id);
    if (idx < 0) {
        return ENOMEM;
    }
    volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
    if (s->surface_id == req->surface_id && s->native_id != 0) {
        if (s->kind == SIM_GPU_KIND_GL) {
            (void)mailbox_send(SIM_GPU_OP_GL_DESTROY_CTX, s->surface_id, 0, 0, 0, NULL, NULL);
        }
        if (s->cpu_slot != SIM_GPU_NO_SLOT) {
            free_cpu_slot(s->cpu_slot);
            s->cpu_slot = SIM_GPU_NO_SLOT;
        }
    }

    uint32_t slot = SIM_GPU_NO_SLOT;
    if (req->kind == SIM_GPU_KIND_CPU) {
        size_t bytes = (size_t)req->stride * req->height;
        if (bytes == 0 || bytes > SIM_GPU_CPU_SLOT_SIZE) {
            return EFBIG;
        }
        slot = alloc_cpu_slot(req->surface_id);
        if (slot == SIM_GPU_NO_SLOT) {
            return ENOMEM;
        }
        memset(cpu_slot_ptr(slot), 0, bytes);
    }

    s->surface_id = req->surface_id;
    s->native_id = g_next_native++;
    s->visible = 0u;
    s->format = req->format ? req->format : SIM_GPU_FMT_RGBX8888;
    s->kind = req->kind;
    s->cpu_slot = slot;
    s->buf_w = req->width;
    s->buf_h = req->height;
    s->buf_stride = req->stride ? req->stride : req->width * 4u;
    s->src_x = 0; s->src_y = 0; s->src_w = (int32_t)req->width; s->src_h = (int32_t)req->height;
    s->dst_x = 0; s->dst_y = 0; s->dst_w = (int32_t)req->width; s->dst_h = (int32_t)req->height;
    s->frame_seq = 0;
    s->fbo_id = 0;
    s->owner_pid = req->owner_pid;
    mem_barrier();

    if (req->kind == SIM_GPU_KIND_GL) {
        int32_t st = 0;
        int rc = mailbox_send(SIM_GPU_OP_GL_CREATE_CTX, req->surface_id,
                              req->width, req->height, s->format, &st, NULL);
        if (rc != 0 || st != 0) {
            fprintf(stderr, "sim-screen: GL_CREATE_CTX surf=%u failed rc=%d st=%d\n",
                    req->surface_id, rc, st);
        }
    }

    if (g_wal) {
        /* A WAL window comes with its client's: invisible, its own z (the low 16
         * bits of its id) until WalControl says otherwise. */
        (void)wal_create(req->surface_id, (int32_t)(req->surface_id & 0xffffu), 0, 0);
        wal_sync();
    } else {
        ilm_flatten(); /* a layer may already name it */
    }
    req->native_id = s->native_id;
    fprintf(stderr, "sim-screen: bind surf=%u native=%u kind=%u %ux%u fmt=%u slot=%u\n",
            s->surface_id, s->native_id, s->kind, s->buf_w, s->buf_h, s->format, s->cpu_slot);
    return EOK;
}

/* The open of /dev/sim-screen each surface was bound through: a client that ends
 * without destroying its windows (killed, _exit) loses them when that open closes,
 * as with the real display servers. */
static const void *g_owner_ocb[SIM_GPU_MAX_SURFACES];

static int handle_win_destroy(const SimDevWinId *req)
{
    int idx = find_surface_by_native(req->native_id);
    if (idx < 0 && req->surface_id != 0) {
        idx = find_surface_idx(req->surface_id);
    }
    if (idx < 0) {
        return EOK;
    }
    volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
    uint32_t sid = s->surface_id;
    if (sid == 256u) {
        /* iDrive's surface never goes: the standby picture holds it, and takes it
         * back when the unit's own iDrive, which had bound it, ends. */
        if (idx == 0 && s->owner_pid != (uint32_t)getpid()) {
            if (s->kind == SIM_GPU_KIND_GL) {
                (void)mailbox_send(SIM_GPU_OP_GL_DESTROY_CTX, sid, 0, 0, 0, NULL, NULL);
            }
            if (s->cpu_slot != SIM_GPU_NO_SLOT) {
                free_cpu_slot(s->cpu_slot);
            }
            g_owner_ocb[idx] = NULL;
            s->native_id = 0;
            fill_standby_surface();
            ilm_flatten();
            (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
        }
        return EOK;
    }
    if (s->kind == SIM_GPU_KIND_GL) {
        (void)mailbox_send(SIM_GPU_OP_GL_DESTROY_CTX, sid, 0, 0, 0, NULL, NULL);
    }
    if (s->cpu_slot != SIM_GPU_NO_SLOT) {
        free_cpu_slot(s->cpu_slot);
    }
    layer_remove_surface(sid);
    memset((void *)s, 0, sizeof(*s));
    s->cpu_slot = SIM_GPU_NO_SLOT;
    g_owner_ocb[idx] = NULL;
    mem_barrier();
    if (g_wal) {
        wal_destroy(sid);
    }
    (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
    fprintf(stderr, "sim-screen: destroy surf=%u native=%u\n", sid, req->native_id);
    return EOK;
}

static int handle_win_post(const SimDevPost *req)
{
    int idx = find_surface_by_native(req->native_id);
    if (idx < 0) {
        return ENOENT;
    }
    volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
    if (s->kind != SIM_GPU_KIND_CPU || s->cpu_slot >= SIM_GPU_CPU_SLOTS) {
        return EINVAL;
    }
    if (req->bytes == 0 || req->bytes > SIM_GPU_CPU_SLOT_SIZE) {
        return EINVAL;
    }
    size_t sz = 0;
    uint8_t *src = NULL;
    int rc = open_guest_shm(req->shm_name, O_RDONLY, &sz, &src);
    if (rc != 0) {
        return -rc;
    }
    size_t copy_n = req->bytes < sz ? req->bytes : sz;
    memcpy(cpu_slot_ptr(s->cpu_slot), src, copy_n);
    munmap(src, sz);

    s->buf_w = req->width;
    s->buf_h = req->height;
    s->buf_stride = req->stride;
    if (req->format) {
        s->format = req->format;
    }
    s->frame_seq++;
    mem_barrier();
    (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
    return EOK;
}

/* The clients' command arenas, kept mapped: mapping 16 MiB for every run
 * cost more than the run. Forgotten when a GL context comes or goes, so a new
 * process with an old name is mapped again. */
#define GL_ARENAS 4
static struct {
    char name[SIM_GPU_SHM_MAX];
    uint8_t *ptr;
    size_t size;
} g_gl_arena[GL_ARENAS];

static void gl_arenas_forget(void)
{
    for (int i = 0; i < GL_ARENAS; ++i) {
        if (g_gl_arena[i].ptr) {
            munmap(g_gl_arena[i].ptr, g_gl_arena[i].size);
        }
        g_gl_arena[i].ptr = NULL;
        g_gl_arena[i].name[0] = '\0';
    }
}

static int gl_arena_get(const char *name, uint8_t **out_ptr)
{
    int free_slot = -1;
    for (int i = 0; i < GL_ARENAS; ++i) {
        if (g_gl_arena[i].ptr && !strncmp(g_gl_arena[i].name, name, SIM_GPU_SHM_MAX)) {
            *out_ptr = g_gl_arena[i].ptr;
            return 0;
        }
        if (!g_gl_arena[i].ptr && free_slot < 0) {
            free_slot = i;
        }
    }
    size_t sz = 0;
    uint8_t *p = NULL;
    int rc = open_guest_shm(name, O_RDWR, &sz, &p);
    if (rc != 0) {
        return rc;
    }
    if (sz < SIM_GPU_GL_ARENA_SIZE) {
        munmap(p, sz);
        return -EINVAL;
    }
    if (free_slot < 0) {
        gl_arenas_forget();
        free_slot = 0;
    }
    snprintf(g_gl_arena[free_slot].name, SIM_GPU_SHM_MAX, "%s", name);
    g_gl_arena[free_slot].ptr = p;
    g_gl_arena[free_slot].size = sz;
    *out_ptr = p;
    return 0;
}

static int handle_gl_run(SimDevGlRun *req)
{
    if (req->cmd_bytes > SIM_NBTGL_CMD_SIZE) {
        return EFBIG;
    }
    if (g_bar2_is_local || g_hdr->host_ready != SIM_GPU_HOST_MAGIC) {
        req->result_bytes = 0;
        req->status = 0;
        return EOK;
    }
    uint8_t *arena_guest = NULL;
    int rc = gl_arena_get(req->shm_name, &arena_guest);
    if (rc != 0) {
        return -rc;
    }

    uint8_t *arena_bar = gl_arena_ptr();
    if (req->cmd_bytes > 0) {
        memcpy(arena_bar + SIM_NBTGL_CMD_OFF, arena_guest + SIM_NBTGL_CMD_OFF, req->cmd_bytes);
        mem_barrier();
    }

    int32_t st = 0;
    uint32_t res_bytes = 0;
    uint32_t op = req->is_swap ? SIM_GPU_OP_GL_SWAP : SIM_GPU_OP_GL_RUN;
    rc = mailbox_send(op, req->surface_id, req->cmd_bytes, req->swap_interval, 0, &st, &res_bytes);
    if (rc == 0 && st == 0 && res_bytes > 0) {
        if (res_bytes > SIM_NBTGL_RESULT_SIZE) {
            res_bytes = SIM_NBTGL_RESULT_SIZE;
        }
        memcpy(arena_guest + SIM_NBTGL_RESULT_OFF, arena_bar + SIM_NBTGL_RESULT_OFF, res_bytes);
    }

    if (req->is_swap && rc == 0 && st == 0) {
        int idx = find_surface_idx(req->surface_id);
        if (idx >= 0) {
            g_hdr->surfaces[idx].frame_seq++;
        }
    }
    req->result_bytes = res_bytes;
    req->status = (rc != 0) ? rc : st;
    return EOK;
}

static int handle_dump_surface(SimDevDump *req)
{
    int idx = find_surface_idx(req->surface_id);
    if (idx < 0 || g_hdr->surfaces[idx].native_id == 0) {
        return ENOENT;
    }
    volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
    uint32_t slot = s->cpu_slot;
    int temp_slot = 0;
    if (s->kind == SIM_GPU_KIND_GL) {
        slot = find_temp_readback_slot();
        if (slot == SIM_GPU_NO_SLOT) {
            return EBUSY;
        }
        temp_slot = 1;
        int32_t st = 0;
        int rc = mailbox_send(SIM_GPU_OP_READBACK, s->surface_id, slot, s->buf_w, s->buf_h, &st, NULL);
        if (rc != 0 || st != 0) {
            return EIO;
        }
    }
    if (slot >= SIM_GPU_CPU_SLOTS) {
        return ENOENT;
    }
    uint32_t stride = s->buf_w * 4u;
    size_t bytes = (size_t)stride * s->buf_h;
    if (bytes == 0 || bytes > SIM_GPU_CPU_SLOT_SIZE) {
        return EFBIG;
    }

    size_t sz = 0;
    uint8_t *dst = NULL;
    int rc = open_guest_shm(req->shm_name, O_RDWR, &sz, &dst);
    if (rc != 0) {
        return -rc;
    }
    if (sz < bytes) {
        munmap(dst, sz);
        return ENOSPC;
    }
    if (!temp_slot && s->buf_stride == stride) {
        memcpy(dst, cpu_slot_ptr(slot), bytes);
    } else if (!temp_slot) {
        const uint8_t *src = cpu_slot_ptr(slot);
        for (uint32_t y = 0; y < s->buf_h; ++y) {
            memcpy(dst + (size_t)y * stride, src + (size_t)y * s->buf_stride, stride);
        }
    } else {
        /* Host readback writes RGBA bottom-up; convert to top-down BGRX for BMP/Screen */
        const uint8_t *src = cpu_slot_ptr(slot);
        for (uint32_t y = 0; y < s->buf_h; ++y) {
            const uint8_t *sr = src + (size_t)(s->buf_h - 1u - y) * stride;
            uint8_t *dr = dst + (size_t)y * stride;
            for (uint32_t x = 0; x < s->buf_w; ++x) {
                dr[x * 4u + 0u] = sr[x * 4u + 2u];
                dr[x * 4u + 1u] = sr[x * 4u + 1u];
                dr[x * 4u + 2u] = sr[x * 4u + 0u];
                dr[x * 4u + 3u] = sr[x * 4u + 3u];
            }
        }
    }
    munmap(dst, sz);
    req->width = s->buf_w;
    req->height = s->buf_h;
    req->stride = stride;
    req->bytes = (uint32_t)bytes;
    req->status = 0;
    return EOK;
}

static int sim_close_ocb(resmgr_context_t *ctp, void *reserved, RESMGR_OCB_T *raw_ocb)
{
    pthread_mutex_lock(&g_lock);
    for (uint32_t i = 0; i < SIM_GPU_MAX_SURFACES; ++i) {
        if (g_owner_ocb[i] == (const void *)raw_ocb) {
            const SimDevWinId id = {g_hdr->surfaces[i].native_id, g_hdr->surfaces[i].surface_id};
            const uint32_t pid = g_hdr->surfaces[i].owner_pid;
            g_owner_ocb[i] = NULL;
            if (id.native_id) {
                char name[64];
                fprintf(stderr, "sim-screen: surf=%u left behind by its client\n", id.surface_id);
                (void)handle_win_destroy(&id);
                snprintf(name, sizeof(name), SIM_GPU_KD_SHM_FMT, (unsigned)pid, (unsigned)id.surface_id);
                (void)shm_unlink(name); /* a KD window's pixels, when it had some */
            }
        }
    }
    pthread_mutex_unlock(&g_lock);
    return iofunc_close_ocb_default(ctp, reserved, (iofunc_ocb_t *)raw_ocb);
}

static int sim_devctl(resmgr_context_t *ctp, io_devctl_t *msg, RESMGR_OCB_T *raw_ocb)
{
    iofunc_ocb_t *ocb = (iofunc_ocb_t *)raw_ocb;
    int sts = iofunc_devctl_default(ctp, msg, ocb);
    if (sts != (int)_RESMGR_DEFAULT) {
        return sts;
    }

    uint32_t dcmd = (uint32_t)msg->i.dcmd;
    void *data = _DEVCTL_DATA(msg->i);
    size_t out_nbytes = 0;
    int err = ENOSYS;

    pthread_mutex_lock(&g_lock);
    switch (dcmd) {
    case DCMD_SIM_GET_INFO: {
        SimDevInfo *out = (SimDevInfo *)data;
        out->panel_w = g_hdr->panel_w;
        out->panel_h = g_hdr->panel_h;
        out->host_ready = (!g_bar2_is_local && g_hdr->host_ready == SIM_GPU_HOST_MAGIC) ? 1u : 0u;
        out->version = SIM_GPU_VERSION;
        out_nbytes = sizeof(*out);
        err = EOK;
        break;
    }
    case DCMD_SIM_WIN_BIND: {
        SimDevWinBind *req = (SimDevWinBind *)data;
        err = handle_win_bind(req);
        if (err == EOK) {
            int idx = req->surface_id ? find_surface_idx(req->surface_id) : -1;
            if (idx >= 0) {
                g_owner_ocb[idx] = ocb;
            }
        }
        out_nbytes = sizeof(*req);
        break;
    }
    case DCMD_SIM_WIN_DESTROY: {
        err = handle_win_destroy((const SimDevWinId *)data);
        break;
    }
    case DCMD_SIM_WIN_POST: {
        err = handle_win_post((const SimDevPost *)data);
        break;
    }
    case DCMD_SIM_WAL_LIST: {
        SimDevWalList *out = (SimDevWalList *)data;
        memset(out, 0, sizeof(*out));
        for (uint32_t i = 0; g_wal && i < SIM_GPU_WAL_MAX; ++i) {
            const WalWindow *w = &g_wal_win[i];
            if (w->id) {
                SimDevWalWindow *o = &out->win[out->count++];
                int idx = find_surface_idx(w->id);
                o->id = w->id;
                o->z = w->z;
                o->visible = w->visible;
                o->bound = idx >= 0 && g_hdr->surfaces[idx].native_id != 0 ? 1u : 0u;
            }
        }
        out_nbytes = sizeof(*out);
        err = g_wal ? EOK : ENOTSUP;
        break;
    }
    case DCMD_SIM_WAL_SET: {
        err = handle_wal_set((const SimDevWalSet *)data);
        break;
    }
    case DCMD_SIM_WIN_VISIBLE: {
        const SimDevSurfaceProp *req = (const SimDevSurfaceProp *)data;
        int idx = find_surface_idx(req->surface_id);
        if (g_wal) {
            err = wal_set_visible(req->surface_id, req->visible);
        } else if (idx >= 0) {
            g_hdr->surfaces[idx].visible = req->visible ? 1u : 0u;
            mem_barrier();
            (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
            err = EOK;
        } else {
            err = ENOENT;
        }
        break;
    }
    case DCMD_SIM_GL_RUN: {
        SimDevGlRun *req = (SimDevGlRun *)data;
        err = handle_gl_run(req);
        out_nbytes = sizeof(*req);
        break;
    }
    case DCMD_SIM_ILM: {
        SimDevIlm *req = (SimDevIlm *)data;
        err = handle_ilm(req);
        out_nbytes = sizeof(*req);
        break;
    }
    case DCMD_SIM_GET_LAYER: {
        /* LayerManagerControl's view: iDrive's layer (WAL mode: the one order). */
        SimDevLayerOrder *req = (SimDevLayerOrder *)data;
        const IlmLayer *l = g_wal ? NULL : ilm_find(SIM_GPU_HMI_LAYER_ID);
        uint32_t n = l ? l->n : g_hdr->layer.order_count;
        if (n > SIM_GPU_MAX_SURFACES) {
            n = SIM_GPU_MAX_SURFACES;
        }
        req->layer_id = g_hdr->layer.layer_id;
        req->count = n;
        for (uint32_t i = 0; i < n; ++i) {
            req->ids[i] = l ? l->order[i] : g_hdr->layer.order[i];
        }
        out_nbytes = sizeof(*req);
        err = EOK;
        break;
    }
    case DCMD_SIM_SET_LAYER: {
        const SimDevLayerOrder *req = (const SimDevLayerOrder *)data;
        IlmLayer *l = g_wal ? NULL : ilm_find(SIM_GPU_HMI_LAYER_ID);
        if (req->layer_id != SIM_GPU_HMI_LAYER_ID || !l) {
            err = ENOENT;
            break;
        }
        uint32_t out = 0;
        uint32_t n = req->count > SIM_GPU_MAX_SURFACES ? SIM_GPU_MAX_SURFACES : req->count;
        for (uint32_t i = 0; i < n; ++i) {
            int idx = find_surface_idx(req->ids[i]);
            if (idx >= 0 && g_hdr->surfaces[idx].native_id != 0) {
                l->order[out++] = req->ids[i];
            }
        }
        l->n = out;
        ilm_flatten();
        (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
        err = EOK;
        break;
    }
    case DCMD_SIM_GET_SURFACE: {
        SimDevSurfaceState *req = (SimDevSurfaceState *)data;
        int idx = find_surface_idx(req->surface_id);
        if (idx >= 0 && g_hdr->surfaces[idx].native_id != 0) {
            volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
            req->native_id = s->native_id;
            req->visible = s->visible;
            req->format = s->format;
            req->kind = s->kind;
            req->width = s->buf_w;
            req->height = s->buf_h;
            req->stride = s->buf_stride;
        } else {
            req->native_id = SIM_GPU_NO_NATIVE;
            req->visible = 0;
            req->format = 0;
            req->kind = SIM_GPU_KIND_NONE;
            req->width = 0;
            req->height = 0;
            req->stride = 0;
        }
        out_nbytes = sizeof(*req);
        err = EOK;
        break;
    }
    case DCMD_SIM_SET_SURF_VIS: {
        const SimDevSurfaceProp *req = (const SimDevSurfaceProp *)data;
        int idx = find_surface_idx(req->surface_id);
        if (g_wal) {
            (void)wal_set_visible(req->surface_id, req->visible);
        } else if (idx >= 0 && g_hdr->surfaces[idx].native_id != 0) {
            g_hdr->surfaces[idx].visible = req->visible ? 1u : 0u;
            mem_barrier();
            (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
        }
        err = EOK;
        break;
    }
    case DCMD_SIM_SET_SURF_SRC: {
        const SimDevSurfaceProp *req = (const SimDevSurfaceProp *)data;
        int idx = find_surface_idx(req->surface_id);
        if (idx >= 0 && g_hdr->surfaces[idx].native_id != 0) {
            volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
            s->src_x = req->x; s->src_y = req->y; s->src_w = req->w; s->src_h = req->h;
            mem_barrier();
            (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
        }
        err = EOK;
        break;
    }
    case DCMD_SIM_SET_SURF_DST: {
        const SimDevSurfaceProp *req = (const SimDevSurfaceProp *)data;
        int idx = find_surface_idx(req->surface_id);
        if (idx >= 0 && g_hdr->surfaces[idx].native_id != 0) {
            volatile SimGpuSurface *s = &g_hdr->surfaces[idx];
            s->dst_x = req->x; s->dst_y = req->y; s->dst_w = req->w; s->dst_h = req->h;
            mem_barrier();
            (void)mailbox_send(SIM_GPU_OP_COMPOSITE, 0, 0, 0, 0, NULL, NULL);
        }
        err = EOK;
        break;
    }
    case DCMD_SIM_DUMP_SURFACE: {
        SimDevDump *req = (SimDevDump *)data;
        err = handle_dump_surface(req);
        out_nbytes = sizeof(*req);
        break;
    }
    default:
        err = ENOSYS;
        break;
    }
    pthread_mutex_unlock(&g_lock);

    if (err != EOK) {
        return err;
    }
    memset(&msg->o, 0, sizeof(msg->o));
    msg->o.ret_val = EOK;
    msg->o.nbytes = out_nbytes;
    return _RESMGR_PTR(ctp, &msg->o, sizeof(msg->o) + out_nbytes);
}

static void install_wal_shadow(void)
{
    if (pathmgr_symlink("/proc/boot/sim-wal", "/fs/sda0/opt/sys/bin/WalControl") == -1 ||
        pathmgr_symlink("/proc/boot/sim-wal", "/opt/sys/bin/WalControl") == -1) {
        fprintf(stderr, "sim-screen: pathmgr_symlink WalControl failed: %s\n", strerror(errno));
    } else {
        fprintf(stderr, "sim-screen: shadowed /opt/sys/bin/WalControl -> /proc/boot/sim-wal\n");
    }
}

static void install_lmc_shadow(void)
{
    const char *env = getenv("NBT_REAL_LAYERMGR");
    if (env && strcmp(env, "1") == 0) {
        fprintf(stderr, "sim-screen: NBT_REAL_LAYERMGR=1, leaving LayerManagerControl untouched\n");
        return;
    }
    if (pathmgr_symlink("/proc/boot/sim-lmc", "/fs/sda0/opt/sys/bin/LayerManagerControl") == -1) {
        fprintf(stderr, "sim-screen: pathmgr_symlink /fs/sda0/... failed: %s\n", strerror(errno));
    } else {
        fprintf(stderr, "sim-screen: shadowed /fs/sda0/opt/sys/bin/LayerManagerControl -> /proc/boot/sim-lmc\n");
    }
    if (pathmgr_symlink("/proc/boot/sim-lmc", "/opt/sys/bin/LayerManagerControl") == -1) {
        fprintf(stderr, "sim-screen: pathmgr_symlink /opt/... failed: %s\n", strerror(errno));
    }
}

int main(void)
{
    const char *compositor = getenv("NBT_SIM_COMPOSITOR");
    g_wal = compositor && strcmp(compositor, "wal") == 0;
    if (init_backing_memory() != 0) {
        fprintf(stderr, "sim-screen: failed to initialize backing memory\n");
        return 1;
    }
    if (g_wal) {
        install_wal_shadow();
    } else {
        install_lmc_shadow();
    }

    dispatch_t *dpp = dispatch_create();
    if (!dpp) {
        perror("sim-screen: dispatch_create");
        return 1;
    }
    resmgr_attr_t rattr;
    memset(&rattr, 0, sizeof(rattr));
    rattr.nparts_max = 1;
    rattr.msg_max_size = 4096;

    resmgr_connect_funcs_t cfuncs;
    resmgr_io_funcs_t ifuncs;
    iofunc_attr_t attr;
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cfuncs, _RESMGR_IO_NFUNCS, &ifuncs);
    ifuncs.devctl = sim_devctl;
    ifuncs.close_ocb = sim_close_ocb;
    iofunc_attr_init(&attr, S_IFNAM | 0666, 0, 0);

    if (resmgr_attach(dpp, &rattr, SIM_GPU_DEV_PATH, _FTYPE_ANY, 0,
                      &cfuncs, &ifuncs, &attr) == -1) {
        perror("sim-screen: resmgr_attach");
        return 1;
    }
    if (g_wal && resmgr_attach(dpp, &rattr, SIM_GPU_WAL_PATH, _FTYPE_ANY, 0,
                               &cfuncs, &ifuncs, &attr) == -1) {
        perror("sim-screen: resmgr_attach " SIM_GPU_WAL_PATH);
        return 1;
    }
    fprintf(stderr, "sim-screen: ready (%s%s, panel=%ux%u, host_ready=%u)\n",
            SIM_GPU_DEV_PATH, g_wal ? ", WAL" : "", g_hdr->panel_w, g_hdr->panel_h,
            (!g_bar2_is_local && g_hdr->host_ready == SIM_GPU_HOST_MAGIC) ? 1u : 0u);

    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    for (;;) {
        ctp = dispatch_block(ctp);
        if (!ctp) {
            return 1;
        }
        dispatch_handler(ctp);
    }
    return 0;
}
