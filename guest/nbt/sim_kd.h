/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Shared by the simulator's clean-room libKD.so, libEGL.so and libGLESv2_CM.so
 * for NBT: the window a KD call makes and an EGL surface draws
 * to, and the test switches read from /dev/shmem/sim-kd.conf.
 *
 * Written from the Khronos OpenKODE 1.0 and EGL 1.4 specifications, the
 * EGL_KHR_lock_surface extension, and the calls NBT Manager and the SDK make
 * (sdk/include/nbt/app/video_kd.hpp). No code or data of the unit's libraries.
 */
#ifndef NBT_SIM_KD_H
#define NBT_SIM_KD_H

#include <stdint.h>

#define SIM_KD_WINDOW_MAGIC 0x4b445731u /* "KDW1" */
#define SIM_KD_CONF_PATH    "/dev/shmem/sim-kd.conf"

typedef struct SimKdWindow {
    uint32_t magic;
    uint32_t wal_id;     /* from the caption: a decimal WAL id */
    int32_t  width;
    int32_t  height;
    int      fd;         /* /dev/sim-screen */
    uint32_t native_id;  /* 0 until realized */
    char     shm_name[64];
    uint8_t *shm;        /* width * height * 4, B G R X */
} SimKdWindow;

/* /dev/shmem/sim-kd.conf, one `key=value` per line:
 *   configs=565lg,8888l   the EGL configs offered: 565 or 8888 (alpha) or 8880,
 *                         then l (lockable) and g (GLES 2 renderable)
 *                         565l,8880g: a unit whose only window with GLES 2 cannot be
 *                         locked (seen on an NBT with software L15184A)
 *   fail=<step>           that step refuses: kdinit, eglinit, window, surface, lock, swap,
 *                         shader, link, draw
 *   hang=<step>           that step never returns
 *   swap_needs_context=1  eglSwapBuffers refuses without a current context
 * False when the file or the key is absent. Implemented in libKD.so. */
int sim_kd_conf(const char *key, char *value, unsigned size);
/* 1 when `fail=step`; never returns when `hang=step`; else 0. */
int sim_kd_fault(const char *step);

/* The surface current to a context, for libGLESv2_CM.so: its pixels, top row
 * first. 0 when there is none. Implemented in libEGL.so. */
typedef struct SimEglTarget {
    uint8_t *pixels;
    int width, height, pitch, bytes; /* bytes: 2 (565) or 4 (B, G, R, X) */
} SimEglTarget;
int sim_egl_target(SimEglTarget *target);
/* A number of its own for the current context, 0: none. */
unsigned sim_egl_context(void);

#endif
