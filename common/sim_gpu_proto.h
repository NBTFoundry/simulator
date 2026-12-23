/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Shared display/GPU protocol between QNX 6.5 guest components and host
 * `nbt-sim-gpu` compositor over QEMU ivshmem-plain BAR2 (1af4:1110, 32 MiB).
 *
 * Fixed-width integer fields only; zero pointers cross processes or VMs.
 * Offset [0x00000000, 0x00001000) is left untouched so ivshmem-probe
 * continues to pass unchanged.
 */
#ifndef NBT_SIM_GPU_PROTO_H
#define NBT_SIM_GPU_PROTO_H

#include <stdint.h>

#ifdef __QNXNTO__
#include <devctl.h>
#endif

#define SIM_GPU_MAGIC        0x53475055u /* "SGPU" */
#define SIM_GPU_VERSION      1u
#define SIM_GPU_HOST_MAGIC   0x48524459u /* "HRDY" */

#define SIM_GPU_PANEL_W      1440u
#define SIM_GPU_PANEL_H      540u
#define SIM_GPU_HMI_LAYER_ID 0x80000000u

#define SIM_GPU_MAX_SURFACES 8u
#define SIM_GPU_CPU_SLOTS    4u

/* BAR2 offsets inside 32 MiB ivshmem-plain */
#define SIM_GPU_BAR2_SIZE      0x02000000u /* 32 MiB */
#define SIM_GPU_HDR_OFF        0x00001000u
#define SIM_GPU_HDR_SIZE       0x0000F000u
#define SIM_GPU_CPU_BASE_OFF   0x00010000u
#define SIM_GPU_CPU_SLOT_SIZE  0x00380000u /* 3.5 MiB (>= 1440*540*4) */
#define SIM_GPU_GL_ARENA_OFF   0x01000000u /* 16 MiB exact NBT_ARENA_SIZE */
#define SIM_GPU_GL_ARENA_SIZE  0x01000000u

/* Pixel formats match QNX Screen 6.5 constants */
#define SIM_GPU_FMT_RGBA8888 8u
#define SIM_GPU_FMT_RGBX8888 9u

/* Surface backing kinds */
#define SIM_GPU_KIND_NONE 0u
#define SIM_GPU_KIND_CPU  1u
#define SIM_GPU_KIND_GL   2u

#define SIM_GPU_NO_SLOT   0xffffffffu
#define SIM_GPU_NO_NATIVE 0xffffffffu

#define SIM_GPU_DEV_PATH "/dev/sim-screen"
#define SIM_GPU_WAL_PATH "/dev/WAL"
#define SIM_GPU_SHM_MAX  64u

enum SimGpuOp {
    SIM_GPU_OP_NONE          = 0u,
    SIM_GPU_OP_GL_CREATE_CTX = 1u, /* arg0=surface_id, arg1=w, arg2=h, arg3=format */
    SIM_GPU_OP_GL_DESTROY_CTX= 2u, /* arg0=surface_id */
    SIM_GPU_OP_GL_RUN        = 3u, /* arg0=surface_id, arg1=cmd_bytes */
    SIM_GPU_OP_GL_SWAP       = 4u, /* arg0=surface_id, arg1=cmd_bytes, arg2=swap_interval */
    SIM_GPU_OP_COMPOSITE     = 5u, /* re-composite all visible surfaces */
    SIM_GPU_OP_READBACK      = 6u  /* arg0=surface_id, arg1=cpu_slot, arg2=w, arg3=h */
};

typedef struct SimGpuLayer {
    uint32_t layer_id;
    uint32_t order_count;
    uint32_t order[SIM_GPU_MAX_SURFACES]; /* front-to-back: order[0] is on top */
    uint32_t pad[6];
} SimGpuLayer;

typedef struct SimGpuSurface {
    uint32_t surface_id;
    uint32_t native_id;  /* 0 when unbound */
    uint32_t visible;    /* 0 or 1 */
    uint32_t format;     /* SIM_GPU_FMT_* */
    uint32_t kind;       /* SIM_GPU_KIND_* */
    uint32_t cpu_slot;   /* 0..SIM_GPU_CPU_SLOTS-1 or SIM_GPU_NO_SLOT */
    uint32_t buf_w;
    uint32_t buf_h;
    uint32_t buf_stride;
    int32_t  src_x;
    int32_t  src_y;
    int32_t  src_w;
    int32_t  src_h;
    int32_t  dst_x;
    int32_t  dst_y;
    int32_t  dst_w;
    int32_t  dst_h;
    uint32_t frame_seq;
    uint32_t fbo_id;
    uint32_t owner_pid;
    uint32_t fade;       /* 0: opaque .. 255: gone */
} SimGpuSurface;

typedef struct SimGpuMailbox {
    uint32_t req_seq;
    uint32_t ack_seq;
    uint32_t op;
    uint32_t arg0;
    uint32_t arg1;
    uint32_t arg2;
    uint32_t arg3;
    int32_t  status;
    uint32_t result;
    uint32_t pad[7];
} SimGpuMailbox;

typedef struct SimGpuHeader {
    uint32_t magic;
    uint32_t version;
    uint32_t host_ready;
    uint32_t panel_w;
    uint32_t panel_h;
    uint32_t guest_ready;
    uint32_t host_frame_seq;
    uint32_t pad[9];
    SimGpuLayer   layer;
    SimGpuSurface surfaces[SIM_GPU_MAX_SURFACES];
    SimGpuMailbox mailbox;
} SimGpuHeader;

#if defined(__STDC_VERSION__) && __STDC_VERSION__ >= 201112L
_Static_assert(sizeof(SimGpuHeader) <= SIM_GPU_HDR_SIZE, "SimGpuHeader fits BAR2 header region");
#endif

/* QNX /dev/sim-screen devctl payloads */
typedef struct SimDevInfo {
    uint32_t panel_w;
    uint32_t panel_h;
    uint32_t host_ready;
    uint32_t version;
} SimDevInfo;

typedef struct SimDevWinBind {
    uint32_t surface_id;
    uint32_t owner_pid;
    uint32_t kind;     /* SIM_GPU_KIND_CPU or SIM_GPU_KIND_GL */
    uint32_t format;   /* SIM_GPU_FMT_* */
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    uint32_t native_id; /* out */
} SimDevWinBind;

typedef struct SimDevWinId {
    uint32_t native_id;
    uint32_t surface_id;
} SimDevWinId;

typedef struct SimDevPost {
    uint32_t native_id;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    uint32_t format;
    uint32_t bytes;
    char     shm_name[SIM_GPU_SHM_MAX];
} SimDevPost;

typedef struct SimDevGlRun {
    uint32_t native_id;
    uint32_t surface_id;
    uint32_t cmd_bytes;
    uint32_t is_swap;
    uint32_t swap_interval;
    uint32_t result_bytes; /* out */
    int32_t  status;       /* out */
    char     shm_name[SIM_GPU_SHM_MAX];
} SimDevGlRun;

typedef struct SimDevLayerOrder {
    uint32_t layer_id;
    uint32_t count;
    uint32_t ids[SIM_GPU_MAX_SURFACES];
} SimDevLayerOrder;

typedef struct SimDevSurfaceProp {
    uint32_t surface_id;
    uint32_t visible;
    int32_t  x;
    int32_t  y;
    int32_t  w;
    int32_t  h;
} SimDevSurfaceProp;

typedef struct SimDevSurfaceState {
    uint32_t surface_id;
    uint32_t native_id;
    uint32_t visible;
    uint32_t format;
    uint32_t kind;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
} SimDevSurfaceState;

typedef struct SimDevDump {
    uint32_t surface_id;
    uint32_t width;      /* out */
    uint32_t height;     /* out */
    uint32_t stride;     /* out */
    uint32_t bytes;      /* out */
    uint32_t status;     /* out: 0 ok */
    char     shm_name[SIM_GPU_SHM_MAX];
} SimDevDump;

/* WAL mode (NBT's compositor): windows by WAL id, a lower z in
 * front, invisible until shown. The firmware's own windows (iDrive's 0x100, the
 * videos') are in the table without pixels of ours. */
/* A KD window's pixels, posted by name: owner pid, WAL id. */
#define SIM_GPU_KD_SHM_FMT "/sim-kd-%u-%u"
#define SIM_GPU_WAL_MAX 32u
#define SIM_GPU_WAL_HMI 0x100u

typedef struct SimDevWalWindow {
    uint32_t id;
    int32_t  z;
    uint32_t visible;
    uint32_t bound; /* 1: a client's surface holds pixels for it */
} SimDevWalWindow;

typedef struct SimDevWalList {
    uint32_t count;
    SimDevWalWindow win[SIM_GPU_WAL_MAX];
} SimDevWalList;

enum SimWalSet {
    SIM_WAL_SET_Z       = 1u, /* value: z */
    SIM_WAL_SET_VISIBLE = 2u, /* value: 0 or 1 */
    SIM_WAL_CREATE      = 3u, /* a window without pixels: value z, value2 visible */
    SIM_WAL_DESTROY     = 4u,
    SIM_WAL_WAKE        = 5u  /* the server's "wake up" notice */
};

typedef struct SimDevWalSet {
    uint32_t id;
    uint32_t what; /* enum SimWalSet */
    int32_t  value;
    int32_t  value2;
} SimDevWalSet;

/* LayerManager model (Evo): layers with their own surface order, the display's
 * layer order, both front first (as LayerManagerControl lists them on a unit).
 * A layer named before anyone made it exists already, visible, as the unit's
 * configured layers do; one a client makes starts invisible. The server flattens
 * all of it into the header's one order for the host compositor. */
#define SIM_ILM_MAX_LAYERS 128u /* iDrive orders 98 on the display */
#define SIM_ILM_MAX_IDS    128u

enum SimIlmOp {
    SIM_ILM_LAYER_CREATE = 1u,  /* id (0: the server picks), a[0] w, a[1] h; out id */
    SIM_ILM_LAYER_REMOVE,
    SIM_ILM_LAYER_LIST,         /* out n, ids */
    SIM_ILM_LAYER_GET,          /* out a[]: enum SimIlmLayerField */
    SIM_ILM_LAYER_SET_VISIBLE,  /* a[0] */
    SIM_ILM_LAYER_SET_OPACITY,  /* a[0]: per mille */
    SIM_ILM_LAYER_SET_SRC,      /* a[0..3]: x y w h */
    SIM_ILM_LAYER_SET_DST,
    SIM_ILM_LAYER_SET_ORDER,    /* n, ids */
    SIM_ILM_LAYER_GET_ORDER,    /* out n, ids */
    SIM_ILM_LAYER_ADD_SURFACE,  /* a[0]: surface, put at the back */
    SIM_ILM_LAYER_DEL_SURFACE,  /* a[0]: surface */
    SIM_ILM_DISPLAY_SET_ORDER,  /* n, ids (layers) */
    SIM_ILM_DISPLAY_GET_ORDER,  /* out n, ids */
    SIM_ILM_SURFACE_LIST,       /* out n, ids */
    SIM_ILM_SURFACE_GET         /* out a[]: enum SimIlmSurfaceField */
};

enum SimIlmLayerField {
    SIM_ILM_L_W = 0, SIM_ILM_L_H, SIM_ILM_L_VISIBLE, SIM_ILM_L_OPACITY,
    SIM_ILM_L_SRC_X, SIM_ILM_L_SRC_Y, SIM_ILM_L_SRC_W, SIM_ILM_L_SRC_H,
    SIM_ILM_L_DST_X, SIM_ILM_L_DST_Y, SIM_ILM_L_DST_W, SIM_ILM_L_DST_H
};

enum SimIlmSurfaceField {
    SIM_ILM_S_VISIBLE = 0, SIM_ILM_S_BUF_W, SIM_ILM_S_BUF_H,
    SIM_ILM_S_SRC_X, SIM_ILM_S_SRC_Y, SIM_ILM_S_SRC_W, SIM_ILM_S_SRC_H,
    SIM_ILM_S_DST_X, SIM_ILM_S_DST_Y, SIM_ILM_S_DST_W, SIM_ILM_S_DST_H,
    SIM_ILM_S_FORMAT, SIM_ILM_S_NATIVE, SIM_ILM_S_PID, SIM_ILM_S_FRAMES
};

typedef struct SimDevIlm {
    uint32_t op; /* enum SimIlmOp */
    uint32_t id;
    int32_t  a[16];
    uint32_t n;
    uint32_t ids[SIM_ILM_MAX_IDS];
} SimDevIlm;

#ifdef __QNXNTO__
#define _SIM_CMD_BASE 0x80u
#define DCMD_SIM_GET_INFO       __DIOF(_DCMD_MISC,  _SIM_CMD_BASE + 0, SimDevInfo)
#define DCMD_SIM_WIN_BIND       __DIOTF(_DCMD_MISC, _SIM_CMD_BASE + 1, SimDevWinBind)
#define DCMD_SIM_WIN_DESTROY    __DIOT(_DCMD_MISC,  _SIM_CMD_BASE + 2, SimDevWinId)
#define DCMD_SIM_WIN_POST       __DIOT(_DCMD_MISC,  _SIM_CMD_BASE + 3, SimDevPost)
#define DCMD_SIM_WIN_VISIBLE    __DIOT(_DCMD_MISC,  _SIM_CMD_BASE + 4, SimDevSurfaceProp)
#define DCMD_SIM_GL_RUN         __DIOTF(_DCMD_MISC, _SIM_CMD_BASE + 5, SimDevGlRun)
#define DCMD_SIM_GET_LAYER      __DIOTF(_DCMD_MISC, _SIM_CMD_BASE + 6, SimDevLayerOrder)
#define DCMD_SIM_SET_LAYER      __DIOT(_DCMD_MISC,  _SIM_CMD_BASE + 7, SimDevLayerOrder)
#define DCMD_SIM_GET_SURFACE    __DIOTF(_DCMD_MISC, _SIM_CMD_BASE + 8, SimDevSurfaceState)
#define DCMD_SIM_SET_SURF_VIS   __DIOT(_DCMD_MISC,  _SIM_CMD_BASE + 9, SimDevSurfaceProp)
#define DCMD_SIM_SET_SURF_SRC   __DIOT(_DCMD_MISC,  _SIM_CMD_BASE + 10, SimDevSurfaceProp)
#define DCMD_SIM_SET_SURF_DST   __DIOT(_DCMD_MISC,  _SIM_CMD_BASE + 11, SimDevSurfaceProp)
#define DCMD_SIM_DUMP_SURFACE   __DIOTF(_DCMD_MISC, _SIM_CMD_BASE + 12, SimDevDump)
#define DCMD_SIM_WAL_LIST       __DIOF(_DCMD_MISC,  _SIM_CMD_BASE + 13, SimDevWalList)
#define DCMD_SIM_WAL_SET        __DIOT(_DCMD_MISC,  _SIM_CMD_BASE + 14, SimDevWalSet)
#define DCMD_SIM_ILM            __DIOTF(_DCMD_MISC, _SIM_CMD_BASE + 15, SimDevIlm)
#endif /* __QNXNTO__ */

#endif /* NBT_SIM_GPU_PROTO_H */
