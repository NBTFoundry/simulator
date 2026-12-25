/* SPDX-License-Identifier: MPL-2.0 */
/*
 * The car's built audio connections: sim-most (the ConnectionMaster) writes them into the
 * shared memory object below, sim-ioamp reads them to know which inputs are heard.
 */
#ifndef SIM_CONN_PROTO_H
#define SIM_CONN_PROTO_H

#include <stdint.h>

#define SIM_CONN_SHM   "/sim-connections"
#define SIM_CONN_MAGIC 0x4e4e4f43u   /* "CONN" */
#define SIM_CONN_MAX   20            /* rows in the car's table */

/* `seq` is odd while the writer changes the rest. */
typedef struct {
    uint32_t magic;
    volatile uint32_t seq;
    volatile uint32_t count;
    volatile uint16_t id[SIM_CONN_MAX];
} SimConnections;

/*
 * The connections to the speakers a program of ours meets, from a car's `audioconn -l`
 * (NBTevo_Y21432J): id, the source's number and name, its class, and the io-amp input it
 * is played from ("": the sound does not pass through io-amp).
 *   SIM_CONN_ENT   entertainment: one at a time, building one removes the other
 *   SIM_CONN_INT   interrupts it: entertainment is not heard meanwhile, and stays built
 *   SIM_CONN_MIX   heard with it (navigation prompts)
 *   SIM_CONN_BASE  always in the table
 */
enum { SIM_CONN_ENT, SIM_CONN_INT, SIM_CONN_MIX, SIM_CONN_BASE };

typedef struct { uint16_t id, src; uint8_t kind; const char *name, *input; } SimConnection;

static const SimConnection kSimConnections[] = {
    { 0x001, 0x1e, SIM_CONN_ENT,  "eSRC_TUNER_FM",          "" },
    { 0x058, 0x1a, SIM_CONN_MIX,  "eSRC_NAV_AUTO",          "input_mono_0" },
    { 0x068, 0x25, SIM_CONN_ENT,  "eSRC_TUNER_DAB",         "" },
    { 0x090, 0x15, SIM_CONN_INT,  "eSRC_TEL_BLUETOOTH",     "" },
    { 0x093, 0x80, SIM_CONN_INT,  "eSRC_TEL_RINGING_BT",    "" },
    { 0x0b8, 0x51, SIM_CONN_INT,  "eSRC_BROWSER",           "input_stereo_3" },
    { 0x0be, 0x32, SIM_CONN_ENT,  "eSRC_USB_1",             "input_stereo_0" },
    { 0x0c1, 0x33, SIM_CONN_ENT,  "eSRC_USB_2",             "input_stereo_0" },
    { 0x0c7, 0x3a, SIM_CONN_ENT,  "eSRC_A2DP",              "" },
    { 0x0ea, 0x3b, SIM_CONN_ENT,  "eSRC_ES_HDD_1",          "input_stereo_0" },
    { 0x1c1, 0x00, SIM_CONN_BASE, "eSRC_TEL_REF",           "" },
    { 0x1d0, 0x85, SIM_CONN_ENT,  "eSRC_BON_BROWSER_ENT",   "input_stereo_0" },
};
#define SIM_CONN_KNOWN ((int)(sizeof kSimConnections / sizeof kSimConnections[0]))

static inline const SimConnection *sim_connection(unsigned id) {
    int i;
    for (i = 0; i < SIM_CONN_KNOWN; i++) if (kSimConnections[i].id == id) return &kSimConnections[i];
    return 0;
}

/* Whether the car plays this io-amp input with these connections built: 1 heard, 0 not,
 * -1 no known connection plays it (heard; nothing says otherwise). */
static inline int sim_input_heard(const char *input, const uint16_t *id, int count) {
    int i, j, known = 0, heard = 0, interrupted = 0;
    for (i = 0; i < SIM_CONN_KNOWN; i++) {
        const SimConnection *c = &kSimConnections[i];
        int built = 0, same = 1;
        for (j = 0; c->input[j] || input[j]; j++) if (c->input[j] != input[j]) { same = 0; break; }
        for (j = 0; j < count; j++) if (id[j] == c->id) built = 1;
        if (built && c->kind == SIM_CONN_INT) interrupted = 1;
        if (!same) continue;
        known = 1;
        if (built) heard |= c->kind == SIM_CONN_ENT ? 1 : 2;
    }
    if (!known) return -1;
    return heard & 2 ? 1 : heard && !interrupted;
}

#endif
