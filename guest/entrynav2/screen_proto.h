/* SPDX-License-Identifier: MPL-2.0 */
/*
 * The EntryNav2's requests to its display server (sim_screen.c), one packet each way on a
 * SOCK_SEQPACKET socket: the structures of sim_gpu_proto.h, as QNX's units send them with
 * devctl. A client's windows go when its connection does.
 */
#ifndef SCREEN_PROTO_H
#define SCREEN_PROTO_H

#include "sim_gpu_proto.h"

#define SCREEN_SOCKET "/run/nbt-sim/screen"
#define SCREEN_FIRST_SURFACE 1000u /* the ids the server gives; 256 is the standby picture */

enum ScreenOp {
    SCREEN_BIND = 1u,   /* SimDevWinBind, answered; surface_id 0: the server gives one */
    SCREEN_DESTROY = 2u, /* SimDevWinId */
    SCREEN_POST = 3u,   /* SimDevPost, answered */
    SCREEN_GL_RUN = 4u, /* SimDevGlRun, answered */
    SCREEN_LAYOUT = 5u, /* ScreenLayout: winston's whole picture */
    SCREEN_DUMP = 6u    /* SimDevDump, answered */
};

typedef struct ScreenView {
    uint32_t surface_id;
    uint32_t fade; /* 0: opaque, 255: gone */
    int32_t src[4]; /* x y w h */
    int32_t dst[4];
} ScreenView;

typedef struct ScreenLayout {
    uint32_t count;
    ScreenView view[SIM_GPU_MAX_SURFACES]; /* front first */
} ScreenLayout;

typedef struct ScreenMsg {
    uint32_t op;
    int32_t error; /* in the answer: errno's */
    union {
        SimDevWinBind bind;
        SimDevWinId id;
        SimDevPost post;
        SimDevGlRun gl;
        ScreenLayout layout;
        SimDevDump dump;
    } u;
} ScreenMsg;

/* In the first bytes of a wl_shm buffer that only stands for a window of the display
 * server's: libEGL's. winston's output (winston_output.c) looks for it. */
#define SCREEN_TAG 0x4d49536eu
typedef struct ScreenTag {
    uint32_t magic;
    uint32_t surface_id;
} ScreenTag;

#endif
