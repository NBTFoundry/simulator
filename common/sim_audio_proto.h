/* SPDX-License-Identifier: MPL-2.0 */
/*
 * The unit's sound, guest to host: one ring of 44100 Hz 16-bit stereo frames in the
 * ivshmem BAR, between the CPU surface slots and the GL arena (sim_gpu_proto.h). The
 * guest's audio server writes what its inputs play, at the pace they play it; the host
 * (nbt-sim-gpu) reads it at its own pace and plays or counts it.
 *
 * - `write_frames` (guest) and `read_frames` (host) count frames since the start and
 *   wrap at 2^32; frame n is at `n % SIM_AUDIO_FRAMES`.
 * - The guest never waits for the host: a host that falls more than a ring behind
 *   starts again from the newest frames.
 * - Silence is not written: while no input plays, `write_frames` stands still.
 */
#ifndef NBT_SIM_AUDIO_PROTO_H
#define NBT_SIM_AUDIO_PROTO_H

#include <stdint.h>

#include "sim_gpu_proto.h"

#define SIM_AUDIO_MAGIC    0x53415544u /* "SAUD" */
#define SIM_AUDIO_VERSION  1u
#define SIM_AUDIO_OFF      0x00F00000u /* after the CPU slots (end 0x00E10000) */
#define SIM_AUDIO_RATE     44100u
#define SIM_AUDIO_CHANNELS 2u
#define SIM_AUDIO_FRAMES   131072u     /* 3 s; a power of two */

typedef struct SimAudioRing {
    uint32_t magic;
    uint32_t version;
    uint32_t rate;
    uint32_t channels;
    uint32_t frames;            /* SIM_AUDIO_FRAMES */
    volatile uint32_t write_frames;
    volatile uint32_t read_frames;
    volatile uint32_t inputs;   /* streams playing now (guest) */
    uint32_t pad[8];
    int16_t data[SIM_AUDIO_FRAMES * SIM_AUDIO_CHANNELS];
} SimAudioRing;

#if defined(__STDC_VERSION__) && __STDC_VERSION__ >= 201112L
_Static_assert(SIM_GPU_CPU_BASE_OFF + SIM_GPU_CPU_SLOTS * SIM_GPU_CPU_SLOT_SIZE <= SIM_AUDIO_OFF,
               "audio ring after the CPU slots");
_Static_assert(SIM_AUDIO_OFF + sizeof(SimAudioRing) <= SIM_GPU_GL_ARENA_OFF,
               "audio ring before the GL arena");
#endif

#endif
