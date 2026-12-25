/* SPDX-License-Identifier: MPL-2.0 */
/*
 * The display server's core, on QNX (sim_screen_srv.c) and on Linux
 * (guest/entrynav2/sim_screen.c), which include it: the surface table and CPU slots
 * in the window shared with the PC, the mailbox to its compositor (`nbt-sim-gpu`), the
 * clients' GL runs, reading a surface back, and the standby picture. The including file
 * maps the window (g_bar2) and calls init_header; one thread at a time in here.
 */

/* Match sdk/include/nbt/guest_proto.h arena offsets inside the 16 MiB GL slice */
#define SIM_NBTGL_RESULT_OFF  (64u << 10)
#define SIM_NBTGL_RESULT_SIZE ((6u << 20) - SIM_NBTGL_RESULT_OFF)
#define SIM_NBTGL_CMD_OFF     (6u << 20)
#define SIM_NBTGL_CMD_SIZE    (9u << 20)

static uint8_t *g_bar2 = NULL;
static int g_bar2_is_local = 0;
static volatile SimGpuHeader *g_hdr = NULL;
static uint32_t g_slot_owner[SIM_GPU_CPU_SLOTS]; /* surface_id or 0 */
static uint32_t g_next_native = 2u;
static uint32_t g_panel_w = SIM_GPU_PANEL_W;
static uint32_t g_panel_h = SIM_GPU_PANEL_H;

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

static void gl_arenas_forget(void);

#define SIM_MAILBOX_SPIN_NS 2000000u
#define IDRIVE_PRIORITY 10

/* Whether this thread may wait awake: giving way only lets threads of its own priority run, so
 * on the one processor of NBT EVO one above iDrive (an application, or this server on its
 * behalf) would keep iDrive from running. */
static int may_spin(void)
{
#ifdef __QNXNTO__
    struct sched_param now;
    int policy;
    if (_syspage_ptr->num_cpu > 1) return 1;
    return pthread_getschedparam(pthread_self(), &policy, &now) == 0 && now.sched_curpriority <= IDRIVE_PRIORITY;
#else
    return 1;
#endif
}

static uint64_t now_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000u + (uint64_t)t.tv_nsec;
}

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

    /* Most answers take the host well under a millisecond, and a sleep on QNX lasts one to
     * two of them whatever it asks for: iDrive makes hundreds of these calls a frame. So the
     * first SIM_MAILBOX_SPIN_NS only give way to others, where that lets iDrive run. */
    uint64_t start = now_ns();
    int spin = 1, longer = may_spin();
    for (unsigned i = 0, naps = 0; naps < 25000u; ++i) {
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
        if (spin) {
            sched_yield();
            if (i >= 100u && i % 16u == 0u) {
                spin = longer && now_ns() - start < SIM_MAILBOX_SPIN_NS;
            }
        } else {
            usleep(200);
            naps++;
        }
    }
    fprintf(stderr, "sim-screen: mailbox timeout op=%u seq=%u\n", op, next_seq);
    return -ETIMEDOUT;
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

/* The window's header, once it is mapped: the host's side of it stays. */
static void init_header(void)
{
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
     * started), else NBT_SIM_PANEL=WxH, else NBT EVO's. */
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
