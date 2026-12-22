// SPDX-License-Identifier: MPL-2.0
/*
 * sim-most: the unit's MOST service (DSYSMOSTServer) for the simulator: NBT EVO's
 * MOSTSubSystem 4.5, NBT's MOSTSubSystemIntel 4.4 (x86 build).
 *
 * iDrive and NBT Manager are clients of that service: iDrive waits for it during its
 * start, the manager takes its controller input and its MOST bridge from it. No ring
 * exists here, so this server is the ring: it gives each client an id, keeps the
 * registry of the FBlocks the clients announce, and passes a message from one client
 * to the clients registered for its FBlock. `sim-most ctl ...` puts messages on that
 * ring by hand, the controller's among them.
 *
 * The car is one ring node (0101) holding values: a function of an FBlock with its
 * status bytes. It answers a Get and a notification request for them, takes a Set, and
 * reports a value when it changes (`sim-most ctl set`). At start it holds the power
 * mode iDrive waits for before it restores its settings, its language among them, the
 * controller (E5.03), which iDrive and NBT Manager both read, and the instrument
 * cluster's (KombiInterface, E0.00) time of day, kept to the guest's clock each minute
 * (iDrive's clock, coded "no automatic time", takes it from there), and trip computer
 * averages (My Vehicle's consumption and speed).
 *
 * In NBT EVO it is also the car's ConnectionMaster (FBlock 03.00), which decides what is
 * heard: a source is, while its audio connection is built (common/sim_conn_proto.h has the
 * connections). Building an entertainment source removes the one before it, as in a car,
 * and each change is reported in the table iDrive and the manager's shim read
 * (HighSyncConnectionTableExt, C03). iDrive builds with the FBlock's own functions (053,
 * 054); programs with the unit's `audioconn`, whose name this program takes: started as
 * `audioconn` it takes that tool's arguments and gives its answers. sim-ioamp plays by it.
 *
 * It speaks through the unit's own DSI library (NBT EVO's libsys_dsi_base.gpp.so.4, the
 * NBT's libsys_dsi_base.so.2, loaded at run time from /opt/sys/lib: the
 * simulator holds none of it), which registers the service at servicebroker and carries
 * the connections. Both libraries lay out their server alike (the asserts below).
 *
 * The controller: NBT EVO's iDrive reads CentralControlSystem35up (E5.03 C46/C47), the
 * NBT's only the older CentralControlSystem (E5.01 C10/C20); each build reports
 * its unit's.
 *
 *   sim-most [-d <device id>] [-q]       the server
 *   sim-most ctl status                  clients, registrations, registry
 *   sim-most ctl send <src> <dst> <fblock> <inst> <function> <op> [<data bytes>...]
 *                                        a message from the ring (hex words)
 *   sim-most ctl node <address> <fblock> <inst>     a ring node's FBlock in the registry
 *   sim-most ctl unnode <fblock> <inst>
 *   sim-most ctl set <fblock> <inst> <function> [<data bytes>...]
 *                                        a value of the car (hex), reported to its controls;
 *                                        a time set by hand (E0.00 515) stops the clock
 *   sim-most ctl comm <state>            communication state (1 = up)
 *   sim-most ctl turn <steps>            the controller's knob: steps right, or left (-2)
 *   sim-most ctl push                    its press
 *   sim-most ctl tilt up|down|left|right
 *   sim-most ctl key menu|back|option [down|up]  its keys (down, up: held until up)
 *   sim-most ctl conn build|remove <id>  an audio connection (hex): what a driver picking a
 *                                        source does (c7 Bluetooth, 1 FM, be USB)
 *   sim-most ctl conn list               the connections built now
 *   sim-most ctl quiet <0|1>             log every message, or not
 *
 *   audioconn -l | -b <id> | -r <id> | -b <src> <sink> [0|1] | -r <src> <sink>
 */
#include <ctype.h>
#include <fcntl.h>
#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>
#include <semaphore.h>
#include <signal.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/mman.h>
#include <sys/neutrino.h>
#include <sys/pathmgr.h>

#include "sim_conn_proto.h"

/* ---- the DSI library's C interface, as the unit's programs use it ---- */

typedef struct dsi_stream {
    uint32_t capacity;
    uint32_t size;       /* with the 16-byte event header */
    int      channel;
    uint32_t read_pos;
    void    *buffer;
    int      error;
    uint8_t  msg[40];
} dsi_stream;

struct dsi_notif {
    uint64_t client;
    uint32_t id;
    uint32_t seq;
    int32_t  session;    /* -1: none */
    int32_t  active;
};
struct dsi_notif_table { int32_t count; int32_t pad; struct dsi_notif e[1]; };
struct dsi_client_conn {
    int32_t  conn_id; int32_t pad;
    uint64_t client;
    uint64_t server;
    int32_t  sb_notification;
    int32_t  to_client[2];
    int32_t  pad2;
};
struct dsi_client_table { int32_t count; int32_t pad; struct dsi_client_conn c[1]; };

typedef struct dsi_server {
    int      unk00, unk04;
    int      id;
    int      running;
    uint64_t server_id;
    char     name[128];
    int      major, minor;
    int      conn_chid;
    int      unk_a4;
    int      chid, chid2;
    int      exit_code;
    struct dsi_notif_table  *notifs;
    struct dsi_client_table *clients;
    void    *active;
    uint64_t cur_client;
    int      cur_seq;
    int      cur_session;
    int      cur_response;
    int  (*write_attribute)(struct dsi_server *, dsi_stream *, unsigned id, int update, int pos, int count);
    void (*process_request)(struct dsi_server *, dsi_stream *, unsigned id);
    void (*internal_event)(struct dsi_server *, int a, int b);
    void (*cleanup)(struct dsi_server *);
    int  (*get_response)(struct dsi_server *, unsigned request);
} dsi_server;

typedef char dsi_stream_is_64[sizeof(dsi_stream) == 64 ? 1 : -1];
typedef char dsi_server_is_232[sizeof(dsi_server) == 0xe8 ? 1 : -1];
typedef char dsi_notifs_at_b4[offsetof(dsi_server, notifs) == 0xb4 ? 1 : -1];
typedef char dsi_callbacks_at_d4[offsetof(dsi_server, write_attribute) == 0xd4 ? 1 : -1];
typedef char dsi_notif_is_24[sizeof(struct dsi_notif) == 24 ? 1 : -1];
typedef char dsi_conn_is_40[sizeof(struct dsi_client_conn) == 40 ? 1 : -1];

static struct {
    int  (*Init)(void);
    int  (*ServerInit)(dsi_server *, const char *interface, const char *role, int major, int minor);
    int  (*ServerRun)(dsi_server *);
    int  (*ServerStop)(dsi_server *, int code);
    void (*ServerFree)(dsi_server *);
    void (*ServerSendResponse)(dsi_server *, int result, unsigned id, dsi_stream *);
    void (*ServerClearActiveSessions)(dsi_server *);
    void (*Open)(dsi_stream *);
    void (*Close)(dsi_stream *);
    int  (*Write)(dsi_stream *, const void *, unsigned size, unsigned align);
    int  (*Read)(dsi_stream *, void *, unsigned size, unsigned align);
    int  (*ReadString)(dsi_stream *, char **);
    int  (*PostInternalEvent)(int chid, int id, int code, int a, int b);
    int  (*TimedSend)(dsi_stream *, const int *channel, int command, uint64_t client, uint64_t server,
                      const uint32_t *event, int timeout_ms);
} D;

enum { RES_OK = 0x200, RES_DATA_OK = 0x202, CMD_DATA_RESPONSE = 8 };

/* ---- DSYSMOSTServer ---- */

#ifdef __X86__
#define DSI_LIBRARY  "libsys_dsi_base.so.2"
#define MOST_ROLE    "MOSTSubSystemIntel"
#define MOST_MINOR   4
#else
#define DSI_LIBRARY  "libsys_dsi_base.gpp.so.4"
#define MOST_ROLE    "MOSTSubSystem"
#define MOST_MINOR   5
#endif

enum {
    REQ_REGISTER_DEVICES = 0x0, REQ_REGISTER_DEVCTRLS = 0x1, REQ_PROCESS_MESSAGE = 0x2,
    REQ_REGISTER_CLIENT = 0x3, REQ_UNREGISTER_DEVICES = 0x4, REQ_UNREGISTER_DEVCTRLS = 0x5,
    REQ_CHANGE_INST_ID = 0x6, REQ_CLEAN_UP = 0x7, REQ_UNREGISTER_CLIENT = 0x8,
    REQ_REGISTER_SUBNET = 0x9, REQ_UNREGISTER_SUBNET = 0xA, REQ_SET_REGISTRY_FILTER = 0xB,
    REQ_SET_COMM_CTRL = 0xC, REQ_REGISTER_EXT_DEVICES = 0xD, REQ_PROCESS_MESSAGE_VECTOR = 0xE,
    REQ_REGISTER_CLIENT_EXT = 0xF, REQ_UNREGISTER_CLIENT_EXT = 0x10, REQ_ENABLE_NOTIFICATION_PROXY = 0x11,

    RSP_MOST_CLIENT = 0x80000000u, INF_PROCESS_MESSAGE = 0x80000001u, RSP_MOST_SUBNET = 0x80000008u,

    ATT_COMM_STATE = 0xC0000000u, ATT_REGISTRY = 0xC0000001u, ATT_DEVICE_ID = 0xC0000002u,
    ATT_COMM_CTRL = 0xC0000003u, ATT_EXT_DEVICE_ID = 0xC0000004u,
};

static const char *const kReqNames[] = {
    "RegisterDevices", "RegisterDevCtrls", "ProcessMessage", "registerMOSTClient",
    "UnregisterDevices", "UnregisterDevCtrls", "ChangeInstID", "CleanUp", "unregisterMOSTClient",
    "registerMOSTSubnet", "unregisterMOSTSubnet", "SetRegistryFilter", "SetCommunicationCtrl",
    "RegisterExtDevices", "ProcessMessageVector", "registerMOSTClientExt",
    "unregisterMOSTClientExt", "EnableNotificationProxy",
};

#define MAX_CLIENTS 32
#define MAX_KEYS    256
#define MAX_NODES   256
#define MAX_DATA    65535
#define MAX_VALUES  64
#define CAR_NODE    0x0101

struct keyset { int n; uint16_t k[MAX_KEYS]; };

struct client {
    int      used;
    uint32_t id;
    uint64_t dsi;        /* the DSI library's id of the connection */
    int      session;    /* of its registered notifications, -1: plain subscriptions */
    char     name[64];
    struct keyset devices, ctrls;
    unsigned sent, received;
};

struct most_msg {
    uint32_t type;
    int32_t  vtag;
    uint32_t vval;
    uint16_t dst, src;
    uint8_t  fblock, inst;
    uint16_t fn;
    uint8_t  op;
    uint32_t tag;
    int32_t  len;
    uint8_t *data;
};

struct node { uint16_t address, key; };
struct car_value { uint8_t fblock, inst; uint16_t fn; int len; uint8_t data[32]; };

static struct {
    dsi_server dsi;                    /* first: the library's part */
    struct client clients[MAX_CLIENTS];
    uint32_t next_client;
    struct node nodes[MAX_NODES];      /* ring nodes named by hand */
    int      nnodes;
    struct car_value values[MAX_VALUES];   /* what the car's node answers with */
    int      nvalues;
    uint32_t comm_state, comm_ctrl;
    uint16_t device_id;
    int      quiet;
    int      clock_by_hand;            /* E0.00 515 set by `ctl set`: no longer kept */
    uint16_t conns[SIM_CONN_MAX];      /* the audio connections built, oldest first */
    int      nconns;
    SimConnections *shared;            /* the same, for sim-ioamp */
    unsigned routed, unrouted, lines;
} S;

static void logf_(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void logf_(const char *fmt, ...) {
    struct timespec ts;
    va_list ap;
    if (S.lines > 200000) return;      /* /tmp is memory */
    S.lines++;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    printf("%5ld.%03ld ", (long)ts.tv_sec, ts.tv_nsec / 1000000);
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    putchar('\n');
    fflush(stdout);
}

/*
 * ---- what goes to the clients ----
 *
 * Never from the server's thread: a client's thread that takes our messages also sends
 * its requests (iDrive's does), so a server that sends while that thread sends to it
 * stops both for good. The server's thread picks the receivers from the library's
 * table of notifications and queues one copy each; this thread sends them, in order.
 */
struct out_item {
    struct out_item *next;
    int      channel[2];
    uint64_t client;
    uint32_t event[4];                 /* 0, result, id, the subscription's sequence number */
    uint32_t len;
    uint8_t  data[1];
};
static pthread_mutex_t g_out_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t g_out_cond = PTHREAD_COND_INITIALIZER;
static struct out_item *g_out_head, *g_out_tail;

static void *sender_thread(void *arg) {
    (void)arg;
    for (;;) {
        struct out_item *it;
        dsi_stream st;
        pthread_mutex_lock(&g_out_lock);
        while (!g_out_head) pthread_cond_wait(&g_out_cond, &g_out_lock);
        it = g_out_head;
        g_out_head = it->next;
        if (!g_out_head) g_out_tail = NULL;
        pthread_mutex_unlock(&g_out_lock);
        D.Open(&st);
        if (it->len) D.Write(&st, it->data, it->len, 1);
        if (D.TimedSend(&st, it->channel, CMD_DATA_RESPONSE, it->client, S.dsi.server_id, it->event, 5000) == -1)
            logf_("send %08x to connection %llx failed: %s", (unsigned)it->event[2],
                  (unsigned long long)it->client, strerror(errno));
        D.Close(&st);
        free(it);
    }
    return NULL;
}

static void out_queue(struct out_item *it) {
    pthread_mutex_lock(&g_out_lock);
    if (g_out_tail) g_out_tail->next = it; else g_out_head = it;
    g_out_tail = it;
    pthread_cond_signal(&g_out_cond);
    pthread_mutex_unlock(&g_out_lock);
}

/*
 * The answer to the request being served, to its client alone, queued as the rest: the
 * NBT's client library sends its next request from the thread that takes our
 * answers (the manager registers its controllers as soon as it is registered), so an
 * answer sent from here would stop both. Sequence number: the client's subscription to
 * the answer, else its request's.
 */
static int respond(dsi_server *s, unsigned result, unsigned id, const dsi_stream *payload) {
    const struct dsi_notif_table *t = s->notifs;
    uint32_t len = payload->size > 16 ? payload->size - 16 : 0;
    struct out_item *it;
    int i, j;
    for (j = 0; s->clients && j < s->clients->count && s->clients->c[j].client != s->cur_client; j++) {}
    if (!s->clients || j == s->clients->count) {
        logf_("answer %08x: no connection %llx", id, (unsigned long long)s->cur_client);
        return 0;
    }
    it = malloc(sizeof *it + len);
    if (!it) return 0;
    it->next = NULL;
    it->channel[0] = s->clients->c[j].to_client[0];
    it->channel[1] = s->clients->c[j].to_client[1];
    it->client = s->cur_client;
    it->event[0] = 0; it->event[1] = result; it->event[2] = id; it->event[3] = (uint32_t)s->cur_seq;
    for (i = 0; t && i < t->count; i++)
        if (t->e[i].client == s->cur_client && t->e[i].id == id) it->event[3] = t->e[i].seq;
    it->len = len;
    if (len) memcpy(it->data, (const uint8_t *)payload->buffer + 16, len);
    out_queue(it);
    return 1;
}

/* On the server's thread. `sessions`: of the clients that registered their notifications
 * and are to get this one; NULL for an attribute, which every subscriber gets. */
static int post(dsi_server *s, unsigned result, unsigned id, const dsi_stream *payload, const int *sessions, int nsessions) {
    const struct dsi_notif_table *t = s->notifs;
    uint32_t len = payload->size > 16 ? payload->size - 16 : 0;
    int i, j, k, posted = 0;
    for (i = 0; t && i < t->count; i++) {
        const struct dsi_notif *e = &t->e[i];
        struct out_item *it;
        if (!e->active || e->id != id) continue;
        if (sessions && e->session != -1) {
            for (k = 0; k < nsessions && sessions[k] != e->session; k++) {}
            if (k == nsessions) continue;
        }
        for (j = 0; s->clients && j < s->clients->count && s->clients->c[j].client != e->client; j++) {}
        if (!s->clients || j == s->clients->count) continue;
        it = malloc(sizeof *it + len);
        if (!it) continue;
        it->next = NULL;
        it->channel[0] = s->clients->c[j].to_client[0];
        it->channel[1] = s->clients->c[j].to_client[1];
        it->client = e->client;
        it->event[0] = 0; it->event[1] = result; it->event[2] = id; it->event[3] = e->seq;
        it->len = len;
        if (len) memcpy(it->data, (const uint8_t *)payload->buffer + 16, len);
        out_queue(it);
        posted++;
    }
    return posted;
}

static int most_write_attribute(dsi_server *s, dsi_stream *out, unsigned id, int update, int pos, int count);

static void notify_attribute(dsi_server *s, unsigned id) {
    dsi_stream out;
    D.Open(&out);
    if (most_write_attribute(s, &out, id, 0, -1, -1)) post(s, RES_DATA_OK, id, &out, NULL, 0);
    D.Close(&out);
}

/* ---- sets and clients ---- */

static int key_find(const struct keyset *s, uint16_t key) {
    int i;
    for (i = 0; i < s->n; i++) if (s->k[i] == key) return i;
    return -1;
}
static int key_add(struct keyset *s, uint16_t key) {
    if (key_find(s, key) >= 0 || s->n >= MAX_KEYS) return 0;
    s->k[s->n++] = key;
    return 1;
}
static int key_del(struct keyset *s, uint16_t key) {
    int i = key_find(s, key);
    if (i < 0) return 0;
    s->k[i] = s->k[--s->n];
    return 1;
}
/* A command to instance 0 goes to whichever instance exists. */
static int key_match(const struct keyset *s, uint8_t fblock, uint8_t inst) {
    int i;
    for (i = 0; i < s->n; i++)
        if ((s->k[i] >> 8) == fblock && (inst == 0 || (s->k[i] & 0xff) == inst)) return 1;
    return 0;
}

static struct client *client_by_id(uint32_t id) {
    int i;
    for (i = 0; i < MAX_CLIENTS; i++)
        if (S.clients[i].used && S.clients[i].id == id) return &S.clients[i];
    return NULL;
}
static struct client *client_by_dsi(uint64_t dsi) {
    int i;
    for (i = 0; i < MAX_CLIENTS; i++)
        if (S.clients[i].used && S.clients[i].dsi == dsi) return &S.clients[i];
    return NULL;
}
static struct client *client_of(dsi_server *s, uint32_t id) {
    struct client *c = client_by_id(id);
    return c ? c : client_by_dsi(s->cur_client);
}

static void registry_changed(dsi_server *s) {
    notify_attribute(s, ATT_REGISTRY);
}

/* The library drops a client that died without telling the server: follow its table. */
static void prune_clients(dsi_server *s) {
    int i, j, changed = 0;
    for (i = 0; i < MAX_CLIENTS; i++) {
        struct client *c = &S.clients[i];
        int alive = 0;
        if (!c->used) continue;
        for (j = 0; s->clients && j < s->clients->count; j++)
            if (s->clients->c[j].client == c->dsi) { alive = 1; break; }
        if (alive) continue;
        logf_("client %u \"%s\" gone", (unsigned)c->id, c->name);
        if (c->devices.n) changed = 1;
        c->used = 0;
    }
    if (changed) registry_changed(s);
}

/* The session of the notifications a client registered with this request's sequence number. */
static int find_session(dsi_server *s) {
    struct dsi_notif_table *t = s->notifs;
    int i;
    for (i = 0; t && i < t->count; i++)
        if (t->e[i].client == s->cur_client && t->e[i].seq == (uint32_t)s->cur_seq && t->e[i].session != -1)
            return t->e[i].session;
    return -1;
}

/* ---- payloads ---- */

static int rd(dsi_stream *in, void *dst, unsigned size, unsigned align) {
    return D.Read(in, dst, size, align) == (int)size;
}
static void wr(dsi_stream *out, const void *src, unsigned size, unsigned align) {
    D.Write(out, src, size, align);
}

static int read_message(dsi_stream *in, struct most_msg *m) {
    memset(m, 0, sizeof *m);
    if (!rd(in, &m->type, 4, 4) || !rd(in, &m->vtag, 4, 4) || !rd(in, &m->vval, 4, 4) ||
        !rd(in, &m->dst, 2, 2) || !rd(in, &m->src, 2, 2) || !rd(in, &m->fblock, 1, 1) ||
        !rd(in, &m->inst, 1, 1) || !rd(in, &m->fn, 2, 2) || !rd(in, &m->op, 1, 1) ||
        !rd(in, &m->tag, 4, 4) || !rd(in, &m->len, 4, 4))
        return 0;
    if (m->len < 0 || m->len > MAX_DATA || (uint32_t)m->len > in->size) return 0;
    if (m->len) {
        m->data = malloc((size_t)m->len);
        if (!m->data || !rd(in, m->data, (unsigned)m->len, 1)) { free(m->data); m->data = NULL; return 0; }
    }
    return 1;
}

static void write_message(dsi_stream *out, const struct most_msg *m) {
    wr(out, &m->type, 4, 4); wr(out, &m->vtag, 4, 4); wr(out, &m->vval, 4, 4);
    wr(out, &m->dst, 2, 2);  wr(out, &m->src, 2, 2);
    wr(out, &m->fblock, 1, 1); wr(out, &m->inst, 1, 1); wr(out, &m->fn, 2, 2); wr(out, &m->op, 1, 1);
    wr(out, &m->tag, 4, 4);  wr(out, &m->len, 4, 4);
    if (m->len) wr(out, m->data, (unsigned)m->len, 1);
}

static void describe(char *buf, size_t size, const struct most_msg *m) {
    int i, n = snprintf(buf, size, "%04X>%04X %02X.%02X fn %03X op %X len %d", m->src, m->dst,
                        m->fblock, m->inst, m->fn, m->op, (int)m->len);
    for (i = 0; i < m->len && i < 24 && n > 0 && (size_t)n + 4 < size; i++)
        n += snprintf(buf + n, size - (size_t)n, "%s%02X", i ? " " : ": ", m->data[i]);
    if (i < m->len && n > 0 && (size_t)n + 4 < size) snprintf(buf + n, size - (size_t)n, " ..");
}

/*
 * One message to the clients registered for its FBlock: a command (op 0..8) to those
 * that hold the FBlock, a report (op 9..F) to those that control it. A client that
 * subscribed plainly gets every message, as on the unit; one that registered its
 * notifications gets those sent while its session is active.
 */
static int route(dsi_server *s, struct client *from, const struct most_msg *in) {
    struct most_msg m = *in;
    dsi_stream out;
    char text[160];
    int sessions[MAX_CLIENTS + 1];
    int i, nsessions = 0, targets = 0, report = in->op >= 9;

    for (i = 0; i < MAX_CLIENTS; i++) {
        struct client *c = &S.clients[i];
        if (!c->used) continue;        /* the sender too: iDrive controls FBlocks it holds */
        if (!key_match(report ? &c->ctrls : &c->devices, in->fblock, in->inst)) continue;
        targets++;
        c->received++;
        if (c->session != -1) sessions[nsessions++] = c->session;
    }
    /* A report nobody registered a control for, addressed to this unit: back to the
     * client it came from, whose own proxies set the notification (iDrive does). */
    if (!targets && report && from && in->dst == S.device_id) {
        targets = 1;
        from->received++;
        if (from->session != -1) sessions[nsessions++] = from->session;
    }
    if (!S.quiet || !targets) {
        describe(text, sizeof text, in);
        logf_("%s %s from %s -> %d client(s)", targets ? "msg" : "msg unrouted", text,
              from ? from->name : "ring", targets);
    }
    if (!targets) { S.unrouted++; return 0; }
    S.routed++;
    m.type = 0; m.vtag = 2; m.vval = 0;          /* a received message */
    D.Open(&out);
    write_message(&out, &m);
    post(s, RES_OK, INF_PROCESS_MESSAGE, &out, sessions, nsessions);
    D.Close(&out);
    return targets;
}

/* ---- the car's values ---- */

static void car_report(dsi_server *s, const struct car_value *v) {
    struct most_msg m;
    memset(&m, 0, sizeof m);
    m.src = CAR_NODE; m.dst = S.device_id; m.fblock = v->fblock; m.inst = v->inst; m.fn = v->fn; m.op = 0xc;
    m.len = v->len; m.data = (uint8_t *)v->data;
    route(s, NULL, &m);
}

/* Stores a value; 1 when its FBlock is new in the registry. */
static int car_store(uint8_t fblock, uint8_t inst, uint16_t fn, const uint8_t *data, int len, struct car_value **out) {
    uint16_t key = (uint16_t)(fblock << 8 | inst);
    struct car_value *v = NULL;
    int i, added = 0;
    for (i = 0; i < S.nvalues && !v; i++)
        if (S.values[i].fblock == fblock && S.values[i].inst == inst && S.values[i].fn == fn) v = &S.values[i];
    if (!v) {
        if (S.nvalues == MAX_VALUES) return -1;
        v = &S.values[S.nvalues++];
        v->fblock = fblock; v->inst = inst; v->fn = fn;
    }
    v->len = len > (int)sizeof v->data ? (int)sizeof v->data : len;
    memcpy(v->data, data, (size_t)v->len);
    for (i = 0; i < S.nnodes && S.nodes[i].key != key; i++) {}
    if (i == S.nnodes && S.nnodes < MAX_NODES) {
        S.nodes[S.nnodes].address = CAR_NODE;
        S.nodes[S.nnodes++].key = key;
        added = 1;
    }
    if (out) *out = v;
    return added;
}

/*
 * ---- the car's audio connections (ConnectionMaster, 03.00) ----
 *
 * The table (C03) as cars report it: two position bytes, then each connection's id and a
 * zero byte. Only entertainment sources and the telephone's reference have been seen in it
 * (car logs), so a source that interrupts or mixes is built but not listed.
 */
#ifndef __X86__
static void conn_publish(dsi_server *s) {
    struct car_value *v = NULL;
    uint8_t row[32];
    int i, n = 2;
    row[0] = row[1] = 0;
    for (i = 0; i < S.nconns; i++) {
        const SimConnection *c = sim_connection(S.conns[i]);
        if (c && (c->kind == SIM_CONN_INT || c->kind == SIM_CONN_MIX)) continue;
        if (n + 3 > (int)sizeof row) break;
        row[n++] = (uint8_t)(S.conns[i] >> 8); row[n++] = (uint8_t)S.conns[i]; row[n++] = 0;
    }
    if (S.shared) {
        S.shared->seq++;
        __sync_synchronize();
        for (i = 0; i < S.nconns; i++) S.shared->id[i] = S.conns[i];
        S.shared->count = (uint32_t)S.nconns;
        __sync_synchronize();
        S.shared->seq++;
    }
    for (i = 0; i < S.nvalues && !v; i++)
        if (S.values[i].fblock == 0x03 && S.values[i].inst == 0x00 && S.values[i].fn == 0xc03) v = &S.values[i];
    if (v && v->len == n && !memcmp(v->data, row, (size_t)n)) return;
    if (car_store(0x03, 0x00, 0xc03, row, n, &v) >= 0 && s) car_report(s, v);
}

static int conn_drop(uint16_t id) {
    int i;
    for (i = 0; i < S.nconns && S.conns[i] != id; i++) {}
    if (i == S.nconns) return 0;
    memmove(&S.conns[i], &S.conns[i + 1], (size_t)(--S.nconns - i) * sizeof S.conns[0]);
    return 1;
}

/* 1 done, 0 refused (no such connection of this car's to the speakers). */
static int conn_change(dsi_server *s, uint16_t id, int build, const char *who) {
    const SimConnection *c = sim_connection(id);
    int i;
    if (!c || c->kind == SIM_CONN_BASE) { logf_("connection 0x%x: %s by %s refused: unknown", id, build ? "build" : "remove", who); return 0; }
    logf_("connection 0x%x %s: %s by %s", id, c->name, build ? "built" : "removed", who);
    if (!build) {
        conn_drop(id);
    } else {
        for (i = 0; c->kind == SIM_CONN_ENT && i < S.nconns; i++) {
            const SimConnection *o = sim_connection(S.conns[i]);
            if (o->kind != SIM_CONN_ENT || o->id == id) continue;
            logf_("connection 0x%x %s: its place taken", o->id, o->name);
            conn_drop(o->id);
            i--;
        }
        for (i = 0; i < S.nconns && S.conns[i] != id; i++) {}
        if (i == S.nconns && S.nconns < SIM_CONN_MAX) S.conns[S.nconns++] = id;
    }
    conn_publish(s);
    return 1;
}

static void conn_init(void) {
    int fd = shm_open(SIM_CONN_SHM, O_RDWR | O_CREAT, 0644);
    if (fd != -1) {
        void *p = ftruncate(fd, sizeof *S.shared) == -1 ? MAP_FAILED :
                  mmap(NULL, sizeof *S.shared, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        close(fd);
        if (p != MAP_FAILED) {
            S.shared = p;
            S.shared->seq = 0;
            S.shared->magic = SIM_CONN_MAGIC;
        }
    }
    S.conns[S.nconns++] = 0x1c1;
    conn_publish(NULL);
    /* In front of the unit's own tool, which needs the real ConnectionMaster. */
    if (pathmgr_symlink("/proc/boot/sim-most", "/fs/sda0/opt/mm/bin/audioconn") == -1 ||
        pathmgr_symlink("/proc/boot/sim-most", "/opt/mm/bin/audioconn") == -1)
        logf_("audioconn: pathmgr_symlink: %s", strerror(errno));
}
#endif

/* Whether a command asks for this value. */
static int car_wanted(const struct car_value *v, const struct most_msg *m) {
    int j;
    if (v->fblock != m->fblock || v->inst != m->inst) return 0;
    if (m->fn == v->fn && m->op == 1) return 1;
    if (m->fn != 0x001 || (m->op != 0 && m->op != 2) || m->len < 3) return 0;
    if (m->data[0] == 0) return 1;
    for (j = 3; m->data[0] == 1 && j + 1 < m->len; j += 2)
        if (((m->data[j] << 8 | m->data[j + 1]) & 0xfff) == v->fn) return 1;
    return 0;
}

/*
 * A command to an FBlock the car holds values of: a Get gives the value, a notification
 * request (function 001, Set: what to do, the device, the functions; 0 = all of them,
 * 1 = these) gives each one asked for, as the FBlock would. A Set of another function
 * is kept as its value, and reported when the car had it or it is a SetGet. Anything else the node takes and leaves unanswered.
 */
static int car_command(dsi_server *s, const struct client *from, const struct most_msg *m) {
    char text[160];
    int i, mine = 0, sent = 0, set;
    if (m->op >= 9) return 0;
    for (i = 0; i < S.nvalues; i++) {
        if (S.values[i].fblock == m->fblock && S.values[i].inst == m->inst) mine = 1;
        sent += car_wanted(&S.values[i], m);
    }
    if (!mine) return 0;
    /* A property set (not the notification matrix, not the function list): kept. */
    set = (m->op == 0 || m->op == 2) && m->fn > 0x001 && m->len > 0;
    if (!S.quiet) {
        describe(text, sizeof text, m);
        logf_("msg %s from %s -> the car%s", text, from ? from->name : "ring",
              set ? " (kept)" : sent ? "" : " (no value to give)");
    }
    S.routed++;
#ifndef __X86__
    /* BuildHighSyncConnection, RemoveHighSyncConnection: iDrive picking a source. */
    if (m->fblock == 0x03 && (m->fn == 0x053 || m->fn == 0x054)) {
        int at = m->op == 6 ? 2 : 0;       /* StartResultAck: the sender's handle first */
        struct most_msg a;
        if (m->len < at + 2) return 1;
        i = conn_change(s, (uint16_t)(m->data[at] << 8 | m->data[at + 1]), m->fn == 0x053, from ? from->name : "ring");
        if (m->op != 2 && m->op != 6) return 1;
        memset(&a, 0, sizeof a);
        a.src = CAR_NODE; a.dst = S.device_id; a.fblock = m->fblock; a.inst = m->inst; a.fn = m->fn;
        a.op = i ? (at ? 0xd : 0xc) : (at ? 0x9 : 0xf);
        a.len = at + (i ? 2 : 1);
        a.data = i ? m->data : (uint8_t[3]){ m->data[0], m->data[at ? 1 : 0], 0x07 };
        if (!i && !at) a.data[0] = 0x07;   /* parameter out of range */
        route(s, NULL, &a);
        return 1;
    }
#endif
    if (set) {
        struct car_value *v = NULL;
        int known = 0;
        for (i = 0; i < S.nvalues; i++)
            if (S.values[i].fblock == m->fblock && S.values[i].inst == m->inst && S.values[i].fn == m->fn) known = 1;
        /* A value the car has reports its change; one a client alone names is only kept. */
        if (car_store(m->fblock, m->inst, m->fn, m->data, m->len, &v) >= 0 && (known || m->op == 2)) car_report(s, v);
        return 1;
    }
    for (i = 0; i < S.nvalues; i++)
        if (car_wanted(&S.values[i], m)) car_report(s, &S.values[i]);
    return 1;
}

/*
 * The cluster's time of day, KombiInterface (E0.00) ShowTimeDate (515), as iDrive reads
 * it: a word it does not use, flags (bit 0: valid), hour, minute, second, day, weekday
 * (1-7, Monday first), month, year (2 bytes). The guest's clock holds the host's local
 * time (sim-rtc), so its UTC fields are the host's.
 */
static int car_time(uint8_t data[11]) {
    time_t now = time(NULL);
    struct tm tm;
    gmtime_r(&now, &tm);
    data[0] = 0; data[1] = 0; data[2] = 0x01;
    data[3] = (uint8_t)tm.tm_hour; data[4] = (uint8_t)tm.tm_min; data[5] = (uint8_t)tm.tm_sec;
    data[6] = (uint8_t)tm.tm_mday; data[7] = (uint8_t)(tm.tm_wday ? tm.tm_wday : 7);
    data[8] = (uint8_t)(tm.tm_mon + 1);
    data[9] = (uint8_t)((tm.tm_year + 1900) >> 8); data[10] = (uint8_t)(tm.tm_year + 1900);
    return 11;
}

/* A new minute: the time again, to the clients that control the cluster. */
static void clock_tick(dsi_server *s) {
    struct car_value *v = NULL;
    uint8_t data[11];
    int i;
    if (S.clock_by_hand) return;
    car_store(0xe0, 0x00, 0x515, data, car_time(data), &v);
    for (i = 0; i < MAX_CLIENTS; i++)
        if (S.clients[i].used && key_match(&S.clients[i].ctrls, 0xe0, 0x00)) { car_report(s, v); break; }
}

static void *clock_thread(void *arg) {
    int last = -1;
    (void)arg;
    for (;;) {
        time_t now = time(NULL);
        int minute = (int)(now / 60);
        if (minute != last && S.dsi.id && D.PostInternalEvent(S.dsi.chid, S.dsi.id, 0, 0, 1) != -1) last = minute;
        sleep(1);
    }
    return NULL;
}

/* ---- the library's callbacks: all on the server's thread ---- */

/*
 * The library's writer: it asks for an attribute's value when a client subscribes and
 * sends it from this thread when we return 1, which stops NBT's client as an
 * answer would (see respond). The value is queued to the subscriber instead and 0 tells
 * the library there is nothing to send.
 */
static int lib_write_attribute(dsi_server *s, dsi_stream *out, unsigned id, int update, int pos, int count) {
    dsi_stream v;
    (void)out;
    D.Open(&v);
    if (most_write_attribute(s, &v, id, update, pos, count) && !respond(s, RES_DATA_OK, id, &v))
        post(s, RES_DATA_OK, id, &v, NULL, 0);
    D.Close(&v);
    return 0;
}

static int most_get_response(dsi_server *s, unsigned request) {
    (void)s;
    if (request == REQ_REGISTER_CLIENT || request == REQ_REGISTER_CLIENT_EXT) return (int)RSP_MOST_CLIENT;
    if (request == REQ_REGISTER_SUBNET) return (int)RSP_MOST_SUBNET;
    return -1;
}

static int most_write_attribute(dsi_server *s, dsi_stream *out, unsigned id, int update, int pos, int count) {
    (void)s; (void)update; (void)pos; (void)count;
    switch (id) {
    case ATT_COMM_STATE: wr(out, &S.comm_state, 4, 4); return 1;
    case ATT_COMM_CTRL:  wr(out, &S.comm_ctrl, 4, 4);  return 1;
    case ATT_DEVICE_ID:
    case ATT_EXT_DEVICE_ID: wr(out, &S.device_id, 2, 2); return 1;
    case ATT_REGISTRY: {
        int32_t n = S.nnodes;
        int i, j;
        for (i = 0; i < MAX_CLIENTS; i++) if (S.clients[i].used) n += S.clients[i].devices.n;
        wr(out, &n, 4, 4);
        for (i = 0; i < S.nnodes; i++) { wr(out, &S.nodes[i].address, 2, 2); wr(out, &S.nodes[i].key, 2, 2); }
        for (i = 0; i < MAX_CLIENTS; i++)
            for (j = 0; S.clients[i].used && j < S.clients[i].devices.n; j++) {
                wr(out, &S.device_id, 2, 2);
                wr(out, &S.clients[i].devices.k[j], 2, 2);
            }
        return 1;
    }
    }
    return 0;
}

static void register_client(dsi_server *s, dsi_stream *in, unsigned id) {
    struct client *c = NULL;
    uint32_t cid = 0xffffffffu;
    char *name = NULL;
    dsi_stream out;
    int i;

    if (id == REQ_REGISTER_CLIENT_EXT) D.ReadString(in, &name);
    for (i = 0; i < MAX_CLIENTS && !c; i++) if (!S.clients[i].used) c = &S.clients[i];
    if (c) {
        memset(c, 0, sizeof *c);
        c->used = 1;
        c->id = cid = ++S.next_client;
        c->dsi = s->cur_client;
        c->session = find_session(s);
        snprintf(c->name, sizeof c->name, "%s", name ? name : "(unnamed)");
        logf_("client %u \"%s\" registered (connection %llx, session %d)", (unsigned)cid, c->name,
              (unsigned long long)c->dsi, c->session);
    } else {
        logf_("client \"%s\" refused: table full", name ? name : "");
    }
    free(name);
    D.Open(&out);
    wr(&out, &cid, 4, 4);
    wr(&out, &S.device_id, 2, 2);
    respond(s, RES_OK, RSP_MOST_CLIENT, &out);
    D.Close(&out);
}

static void keys_request(dsi_server *s, dsi_stream *in, unsigned id) {
    uint32_t cid = 0;
    int32_t n = 0;
    struct client *c;
    char text[200];
    int i, len = 0, changed = 0;

    if (!rd(in, &cid, 4, 4) || !rd(in, &n, 4, 4) || n < 0 || n > MAX_KEYS) {
        logf_("req %s: short payload", kReqNames[id]);
        return;
    }
    c = client_of(s, cid);
    text[0] = 0;
    for (i = 0; i < n; i++) {
        uint16_t key = 0;
        if (!rd(in, &key, 2, 2)) break;
        if (len >= 0 && (size_t)len + 8 < sizeof text) len += snprintf(text + len, sizeof text - (size_t)len, " %04X", key);
        if (!c) continue;
        switch (id) {
        case REQ_REGISTER_DEVICES:    changed |= key_add(&c->devices, key); break;
        case REQ_UNREGISTER_DEVICES:  changed |= key_del(&c->devices, key); break;
        case REQ_REGISTER_DEVCTRLS:   key_add(&c->ctrls, key); break;
        case REQ_UNREGISTER_DEVCTRLS: key_del(&c->ctrls, key); break;
        default: break;                /* registry filter: every client gets the whole registry */
        }
    }
    logf_("req %s client %u \"%s\":%s", kReqNames[id], (unsigned)cid, c ? c->name : "?", text);
    if (changed) registry_changed(s);
    /* The knob's position, for a client registering the controller: its base. NBT's controller
     * reports it on start-up; in NBT EVO the manager's GUI, which stays started while hidden,
     * has heard it go by long before it is shown (a car's debug log: "input down (ignored:
     * hidden)"), where here it starts with the manager shown. */
#ifdef __X86__
    if (c && id == REQ_REGISTER_DEVCTRLS && strstr(text, " E501"))
        for (i = 0; i < S.nvalues; i++)
            if (S.values[i].fblock == 0xe5 && S.values[i].inst == 0x01 && S.values[i].fn == 0xc10) car_report(s, &S.values[i]);
#else
    if (c && id == REQ_REGISTER_DEVCTRLS && strstr(text, " E503"))
        for (i = 0; i < S.nvalues; i++)
            if (S.values[i].fblock == 0xe5 && S.values[i].inst == 0x03 && S.values[i].fn == 0xc46) car_report(s, &S.values[i]);
#endif
}

static void most_process_request(dsi_server *s, dsi_stream *in, unsigned id) {
    struct client *c;
    struct most_msg m;
    uint32_t cid = 0, u = 0;
    int32_t n = 0;
    int i;

    prune_clients(s);
    switch (id) {
    case REQ_REGISTER_CLIENT:
    case REQ_REGISTER_CLIENT_EXT:
        register_client(s, in, id);
        break;
    case REQ_REGISTER_DEVICES: case REQ_REGISTER_DEVCTRLS:
    case REQ_UNREGISTER_DEVICES: case REQ_UNREGISTER_DEVCTRLS:
    case REQ_SET_REGISTRY_FILTER:
        keys_request(s, in, id);
        break;
    case REQ_PROCESS_MESSAGE:
        if (!rd(in, &cid, 4, 4) || !read_message(in, &m)) { logf_("req ProcessMessage: bad payload"); break; }
        c = client_of(s, cid);
        if (c) c->sent++;
        if (!car_command(s, c, &m)) route(s, c, &m);
        free(m.data);
        break;
    case REQ_PROCESS_MESSAGE_VECTOR:
        if (!rd(in, &cid, 4, 4) || !rd(in, &n, 4, 4) || n < 0 || n > 1024) { logf_("req ProcessMessageVector: bad payload"); break; }
        c = client_of(s, cid);
        for (i = 0; i < n; i++) {
            if (!read_message(in, &m)) { logf_("req ProcessMessageVector: message %d of %d unreadable", i, (int)n); break; }
            if (c) c->sent++;
            if (!car_command(s, c, &m)) route(s, c, &m);
            free(m.data);
        }
        break;
    case REQ_UNREGISTER_CLIENT:
    case REQ_UNREGISTER_CLIENT_EXT:
        c = client_by_dsi(s->cur_client);
        logf_("req %s \"%s\"", kReqNames[id], c ? c->name : "?");
        if (c) {
            int had = c->devices.n;
            c->used = 0;
            if (had) registry_changed(s);
        }
        break;
    case REQ_REGISTER_SUBNET: {
        uint16_t subnet = 0;
        dsi_stream out;
        rd(in, &subnet, 2, 2);
        c = client_by_dsi(s->cur_client);
        u = c ? c->id : 0;
        logf_("req registerMOSTSubnet %04X \"%s\"", subnet, c ? c->name : "?");
        D.Open(&out);
        wr(&out, &u, 4, 4);
        respond(s, RES_OK, RSP_MOST_SUBNET, &out);
        D.Close(&out);
        break;
    }
    case REQ_SET_COMM_CTRL:
        if (rd(in, &u, 4, 4)) {
            logf_("req SetCommunicationCtrl %u", (unsigned)u);
            S.comm_ctrl = u;
            notify_attribute(s, ATT_COMM_CTRL);
        }
        break;
    default:
        rd(in, &u, 4, 4);
        logf_("req %s (0x%x) first word %08x: nothing to do", id < sizeof kReqNames / sizeof kReqNames[0] ? kReqNames[id] : "?",
              id, (unsigned)u);
        break;
    }
}

/* ---- commands by hand: `sim-most ctl ...`, run on the server's thread ---- */

#define CTL_NAME "sim-most"
#define CTL_TYPE (_IO_MAX + 0x51)

struct ctl_msg { uint16_t type; uint16_t pad; char text[1024]; };
struct ctl_req { char cmd[1024]; char out[6000]; sem_t done; };

static void out_add(struct ctl_req *r, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void out_add(struct ctl_req *r, const char *fmt, ...) {
    size_t n = strlen(r->out);
    va_list ap;
    if (n + 2 >= sizeof r->out) return;
    va_start(ap, fmt);
    vsnprintf(r->out + n, sizeof r->out - n, fmt, ap);
    va_end(ap);
}

static void ctl_status(dsi_server *s, struct ctl_req *r) {
    int i, j;
    out_add(r, "%s %d.%d device %04X comm %u routed %u unrouted %u\n", s->name, s->major, s->minor,
            S.device_id, (unsigned)S.comm_state, S.routed, S.unrouted);
    for (i = 0; i < MAX_CLIENTS; i++) {
        struct client *c = &S.clients[i];
        if (!c->used) continue;
        out_add(r, "client %u \"%s\" session %d sent %u received %u\n", (unsigned)c->id, c->name, c->session,
                c->sent, c->received);
        out_add(r, "  holds:");
        for (j = 0; j < c->devices.n; j++) out_add(r, " %04X", c->devices.k[j]);
        out_add(r, "\n  controls:");
        for (j = 0; j < c->ctrls.n; j++) out_add(r, " %04X", c->ctrls.k[j]);
        out_add(r, "\n");
    }
    for (i = 0; i < S.nnodes; i++) out_add(r, "node %04X holds %04X\n", S.nodes[i].address, S.nodes[i].key);
    for (i = 0; i < S.nvalues; i++) {
        const struct car_value *v = &S.values[i];
        out_add(r, "value %02X.%02X fn %03X:", v->fblock, v->inst, v->fn);
        for (j = 0; j < v->len; j++) out_add(r, " %02X", v->data[j]);
        out_add(r, "\n");
    }
}

/*
 * The controller as NBT EVO's iDrive and NBT Manager read it: CentralControlSystem35up,
 * FBlock E5 instance 03 on the car's node, reports RotaryEncoderState (C46, 8 bytes: counter,
 * position (2, absolute), press, tilt (0 centred, 1 up, 4 right, 7 down, 10 left), 3 unused;
 * iDrive drops a shorter one and keeps asking) and PushButtonsState (C47: one byte a key,
 * MENU, BACK, OPTION first). Both are values of the car, so a notification request gets
 * the state.
 */
static void controller_report(dsi_server *s, uint8_t inst, uint16_t fn, const uint8_t *data, int len) {
    struct car_value *v = NULL;
    if (car_store(0xe5, inst, fn, data, len, &v) >= 0) car_report(s, v);
}

/* `key <name> [down|up]`: the key's index in kKeys, and whether it is pressed (1),
 * released (0) or both, a press then a release (-1); -1 for no such key. */
static int key_arg(const char *arg, int *state) {
    static const char *const kKeys[] = { "menu", "back", "option" };
    size_t n = strcspn(arg, " \t");
    const char *rest = arg + n + strspn(arg + n, " \t");
    int i;
    *state = !*rest ? -1 : !strcmp(rest, "down") ? 1 : !strcmp(rest, "up") ? 0 : -2;
    if (*state == -2) return -1;
    for (i = 0; i < 3; i++)
        if (strlen(kKeys[i]) == n && !strncmp(arg, kKeys[i], n)) return i;
    return -1;
}

#ifdef __X86__
/*
 * NBT's controller: CentralControlSystem, FBlock E5 instance 01, reports
 * the knob's position in ccsRotaryEncoder (C10, 7 bytes: counter, 0, 0 (FF: no value),
 * position (2), 1E, 0 (else a new base)) and each key in ccsPushButton (C20, 7 bytes:
 * counter, 0, 0, state (1 pressed, 0 released), direction (tilt: 1 up, 2 right, 4 down,
 * 8 left), cluster (1E the press, sensor 1; 1D the tilt; 00 the hard keys, sensor bit
 * 1 MENU, 2 BACK, 4 OPTION), sensor).
 */
static void ccs_button(dsi_server *s, uint8_t *counter, uint8_t direction, uint8_t cluster, uint8_t sensor) {
    uint8_t b[7] = { 0, 0, 0, 1, 0, 0, 0 };
    b[0] = (*counter)++; b[4] = direction; b[5] = cluster; b[6] = sensor;
    controller_report(s, 0x01, 0xc20, b, sizeof b);
    b[0] = (*counter)++; b[3] = 0; b[4] = 0;
    controller_report(s, 0x01, 0xc20, b, sizeof b);
}

static int controller_command(dsi_server *s, const char *cmd, const char *arg) {
    static uint16_t position = 100;
    static uint8_t counter;
    uint8_t knob[7] = { 0, 0, 0, 0, 0, 0x1e, 0 };

    if (!strcmp(cmd, "turn")) {
        position = (uint16_t)(position + atoi(arg));
        knob[0] = counter++; knob[3] = (uint8_t)(position >> 8); knob[4] = (uint8_t)position;
        controller_report(s, 0x01, 0xc10, knob, sizeof knob);
    } else if (!strcmp(cmd, "push")) {
        ccs_button(s, &counter, 0, 0x1e, 0x01);
    } else if (!strcmp(cmd, "tilt")) {
        uint8_t d = !strcmp(arg, "up") ? 1 : !strcmp(arg, "right") ? 2 : !strcmp(arg, "down") ? 4 : !strcmp(arg, "left") ? 8 : 0;
        if (!d) return -1;
        ccs_button(s, &counter, d, 0x1d, 0);
    } else if (!strcmp(cmd, "key")) {
        int state, k = key_arg(arg, &state);
        uint8_t b[7] = { 0, 0, 0, 0, 0, 0, 0 };
        if (k < 0) return -1;
        if (state < 0) {
            ccs_button(s, &counter, 0, 0, (uint8_t)(1u << k));
        } else {  /* held: down now, up by a later command */
            b[0] = counter++; b[3] = (uint8_t)state; b[6] = (uint8_t)(1u << k);
            controller_report(s, 0x01, 0xc20, b, sizeof b);
        }
    } else return 0;
    return 1;
}
#else
static int controller_command(dsi_server *s, const char *cmd, const char *arg) {
    static uint16_t position = 100;
    static uint8_t counter;
    uint8_t knob[8] = { 0, 0, 0, 0, 0, 0, 0, 0 }, keys[7] = { 0, 0, 0, 0, 0, 0, 0 };
    int press = 0, tilt = 0, key = -1, state = -1;

    if (!strcmp(cmd, "turn")) position = (uint16_t)(position + atoi(arg));
    else if (!strcmp(cmd, "push")) press = 1;
    else if (!strcmp(cmd, "tilt")) {
        tilt = !strcmp(arg, "up") ? 1 : !strcmp(arg, "right") ? 4 : !strcmp(arg, "down") ? 7 : !strcmp(arg, "left") ? 10 : 0;
        if (!tilt) return -1;
    } else if (!strcmp(cmd, "key")) {
        key = key_arg(arg, &state);
        if (key < 0) return -1;
    } else return 0;

    if (key >= 0) {
        if (state != 0) {
            keys[key] = 1;
            controller_report(s, 0x03, 0xc47, keys, sizeof keys);
        }
        if (state != 1) {  /* held: up by a later command */
            keys[key] = 0;
            controller_report(s, 0x03, 0xc47, keys, sizeof keys);
        }
        return 1;
    }
    knob[0] = counter++; knob[1] = (uint8_t)(position >> 8); knob[2] = (uint8_t)position;
    knob[3] = (uint8_t)press; knob[4] = (uint8_t)tilt;
    controller_report(s, 0x03, 0xc46, knob, sizeof knob);
    if (press || tilt) {
        knob[0] = counter++; knob[3] = knob[4] = 0;
        controller_report(s, 0x03, 0xc46, knob, sizeof knob);
    }
    return 1;
}
#endif

/* `conn ...`, and `audioconn` through it; the answers are that tool's words (car logs). */
static void conn_command(dsi_server *s, struct ctl_req *r, char *arg) {
#ifdef __X86__
    (void)s; (void)arg;
    out_add(r, "sim-most: the NBT has no audio connections\n");
#else
    char verb[16] = "", who[32] = "ctl";
    unsigned a = 0, b = 0;
    int i, n = sscanf(arg, "%15s %x %x", verb, &a, &b), build = !strcmp(verb, "build") || !strcmp(verb, "focus");
    if (!strncmp(r->cmd, "audioconn", 9)) snprintf(who, sizeof who, "audioconn");
    if (!strcmp(verb, "list")) {
        for (i = 0; i < S.nconns; i++) {
            const SimConnection *c = sim_connection(S.conns[i]);
            out_add(r, "0x%x %s\n", S.conns[i], c ? c->name : "?");
        }
    } else if (n >= 3 && (!strcmp(verb, "focus") || !strcmp(verb, "unfocus"))) {
        for (i = 0; i < SIM_CONN_KNOWN && (b != 1 || kSimConnections[i].src != a); i++) {}
        if (i < SIM_CONN_KNOWN && conn_change(s, kSimConnections[i].id, build, who))
            out_add(r, "%s(0x%x,0x%x) CMCommand successfully executed\n", build ? "requestFocus" : "releaseFocus", a, b);
        else
            out_add(r, "sim-most: no connection from source 0x%x to sink 0x%x\n", a, b);
    } else if (n >= 2 && (!strcmp(verb, "build") || !strcmp(verb, "remove"))) {
        if (conn_change(s, (uint16_t)a, build, who))
            out_add(r, "%sHighSyncConnection(0x%x) CMCommand successfully executed\n", build ? "Build" : "Remove", a);
        else
            out_add(r, "sim-most: no connection 0x%x\n", a);
    } else {
        out_add(r, "sim-most: conn build|remove <id> | list\n");
    }
#endif
}

static void most_internal_event(dsi_server *s, int a, int b) {
    struct ctl_req *r = (struct ctl_req *)(intptr_t)a;
    unsigned long v[6 + 64];
    char *p, *end;
    int n = 0;
    if (!r) {
        if (b == 1) clock_tick(s);
        return;
    }
    prune_clients(s);
    for (p = r->cmd; *p && !isspace((unsigned char)*p); p++) {}
    if (*p) *p++ = 0;
    while (isspace((unsigned char)*p)) p++;
    if (!strcmp(r->cmd, "conn") || !strcmp(r->cmd, "audioconn")) {
        conn_command(s, r, p);
        sem_post(&r->done);
        return;
    }
    n = controller_command(s, r->cmd, p);
    if (n) {
        out_add(r, n > 0 ? "ok\n" : "sim-most: wrong argument: %s\n", p);
        sem_post(&r->done);
        return;
    }
    for (; n < (int)(sizeof v / sizeof v[0]); n++) {
        v[n] = strtoul(p, &end, 16);
        if (end == p) break;
        p = end;
    }
    if (!strcmp(r->cmd, "status")) {
        ctl_status(s, r);
    } else if (!strcmp(r->cmd, "send") && n >= 6) {
        struct most_msg m;
        uint8_t data[64];
        int i;
        memset(&m, 0, sizeof m);
        m.src = (uint16_t)v[0]; m.dst = (uint16_t)v[1]; m.fblock = (uint8_t)v[2]; m.inst = (uint8_t)v[3];
        m.fn = (uint16_t)v[4]; m.op = (uint8_t)v[5];
        for (i = 6; i < n; i++) data[i - 6] = (uint8_t)v[i];
        m.len = n - 6; m.data = data;
        out_add(r, "%d client(s)\n", route(s, NULL, &m));
    } else if (!strcmp(r->cmd, "set") && n >= 3) {
        struct car_value *value = NULL;
        uint8_t data[32];
        int i, added;
        for (i = 3; i < n && i - 3 < (int)sizeof data; i++) data[i - 3] = (uint8_t)v[i];
        added = car_store((uint8_t)v[0], (uint8_t)v[1], (uint16_t)(v[2] & 0xfff), data, i - 3, &value);
        if (v[0] == 0xe0 && v[1] == 0x00 && (v[2] & 0xfff) == 0x515) S.clock_by_hand = 1;
        if (added < 0) {
            out_add(r, "sim-most: no room for another value\n");
        } else {
            if (added) registry_changed(s);
            car_report(s, value);
            out_add(r, "ok\n");
        }
    } else if (!strcmp(r->cmd, "node") && n == 3 && S.nnodes < MAX_NODES) {
        S.nodes[S.nnodes].address = (uint16_t)v[0];
        S.nodes[S.nnodes++].key = (uint16_t)(v[1] << 8 | (v[2] & 0xff));
        registry_changed(s);
        out_add(r, "ok\n");
    } else if (!strcmp(r->cmd, "unnode") && n == 2) {
        uint16_t key = (uint16_t)(v[0] << 8 | (v[1] & 0xff));
        int i, found = 0;
        for (i = 0; i < S.nnodes; i++)
            if (S.nodes[i].key == key) { S.nodes[i--] = S.nodes[--S.nnodes]; found = 1; }
        if (found) registry_changed(s);
        out_add(r, found ? "ok\n" : "no such node\n");
    } else if (!strcmp(r->cmd, "comm") && n == 1) {
        S.comm_state = (uint32_t)v[0];
        notify_attribute(s, ATT_COMM_STATE);
        out_add(r, "ok\n");
    } else if (!strcmp(r->cmd, "quiet") && n == 1) {
        S.quiet = v[0] != 0;
        out_add(r, "ok\n");
    } else {
        out_add(r, "sim-most: unknown command or wrong arguments: %s\n", r->cmd);
    }
    sem_post(&r->done);
}

static void *ctl_thread(void *arg) {
    name_attach_t *na = name_attach(NULL, CTL_NAME, 0);
    (void)arg;
    if (!na) { logf_("ctl: name_attach: %s", strerror(errno)); return NULL; }
    for (;;) {
        union { struct _pulse pulse; struct ctl_msg m; } msg;
        struct ctl_req *r;
        struct timespec until;
        int rcvid = MsgReceive(na->chid, &msg, sizeof msg, NULL);
        if (rcvid == -1) { if (errno == EINTR) continue; break; }
        if (rcvid == 0) {
            if (msg.pulse.code == _PULSE_CODE_DISCONNECT) ConnectDetach(msg.pulse.scoid);
            continue;
        }
        if (msg.m.type == _IO_CONNECT) { MsgReply(rcvid, EOK, NULL, 0); continue; }
        if (msg.m.type != CTL_TYPE) { MsgError(rcvid, ENOSYS); continue; }
        r = calloc(1, sizeof *r);
        if (!r) { MsgError(rcvid, ENOMEM); continue; }
        msg.m.text[sizeof msg.m.text - 1] = 0;
        snprintf(r->cmd, sizeof r->cmd, "%s", msg.m.text);
        sem_init(&r->done, 0, 0);
        if (!S.dsi.id || D.PostInternalEvent(S.dsi.chid, S.dsi.id, 0, (int)(intptr_t)r, 0) == -1) {
            static const char kNotReady[] = "sim-most: not registered at servicebroker yet\n";
            MsgReply(rcvid, EOK, kNotReady, sizeof kNotReady);
            free(r);
            continue;
        }
        clock_gettime(CLOCK_REALTIME, &until);
        until.tv_sec += 5;
        if (sem_timedwait(&r->done, &until) == -1) {
            /* The server's thread still holds the request: leave it. */
            static const char kBusy[] = "sim-most: no answer in 5 s (a client is not reading)\n";
            MsgReply(rcvid, EOK, kBusy, sizeof kBusy);
            continue;
        }
        MsgReply(rcvid, EOK, r->out, strlen(r->out) + 1);
        sem_destroy(&r->done);
        free(r);
    }
    return NULL;
}

static int ctl_client(int argc, char **argv) {
    struct ctl_msg m;
    char out[6000];
    int i, coid = name_open(CTL_NAME, 0);
    size_t n = 0;
    if (coid == -1) { fprintf(stderr, "sim-most: not running\n"); return 1; }
    memset(&m, 0, sizeof m);
    m.type = CTL_TYPE;
    for (i = 0; i < argc && n + 1 < sizeof m.text; i++)
        n += (size_t)snprintf(m.text + n, sizeof m.text - n, "%s%s", i ? " " : "", argv[i]);
    out[0] = 0;
    if (MsgSend(coid, &m, sizeof m, out, sizeof out) == -1) { perror("sim-most"); return 1; }
    out[sizeof out - 1] = 0;
    fputs(out, stdout);
    return strncmp(out, "sim-most:", 9) ? 0 : 1;
}

#ifndef __X86__
/* The unit's `audioconn`, as its usage says (every number is hex). */
static int audioconn_main(int argc, char **argv) {
    const char *op = argc > 1 ? argv[1] : "";
    char *cmd[4] = { "audioconn", NULL, NULL, NULL };
    int i;
    if (!strcmp(op, "-l")) {
        for (i = 0; i < SIM_CONN_KNOWN; i++)
            printf("ConnId=0x%x:  [0x%x] %s - [0x1] eSNK_SPEAKERS\n", kSimConnections[i].id, kSimConnections[i].src,
                   kSimConnections[i].name);
        return 0;
    }
    if (argc < 3 || (strcmp(op, "-b") && strcmp(op, "-r"))) {
        fprintf(stderr, "use audioconn [-l]  [-b|-r <connId>]  [-b|-r <src> <snk> [0|1]]\n");
        return 1;
    }
    cmd[1] = argc > 3 ? (op[1] == 'b' ? "focus" : "unfocus") : (op[1] == 'b' ? "build" : "remove");
    cmd[2] = argv[2];
    cmd[3] = argc > 3 ? argv[3] : NULL;
    return ctl_client(argc > 3 ? 4 : 3, cmd);
}
#endif

/* ---- start ---- */

static void on_term(int sig) {
    (void)sig;
    if (D.ServerStop) D.ServerStop(&S.dsi, 0);
}

static int load_dsi(void) {
    static const char *const kPaths[] = { DSI_LIBRARY, "/opt/sys/lib/" DSI_LIBRARY };
    static const struct { const char *name; size_t at; } kSyms[] = {
#define SYM(field, name) { name, offsetof(__typeof__(D), field) }
        SYM(Init, "DSIInit"), SYM(ServerInit, "DSIServerInit"), SYM(ServerRun, "DSIServerRun"),
        SYM(ServerStop, "DSIServerStop"), SYM(ServerFree, "DSIServerFree"),
        SYM(ServerSendResponse, "DSIServerSendResponse"),
        SYM(ServerClearActiveSessions, "DSIServerClearActiveSessions"),
        SYM(Open, "DSIOpen"), SYM(Close, "DSIClose"), SYM(Write, "DSIWrite"), SYM(Read, "DSIRead"),
        SYM(ReadString, "DSIReadString"), SYM(PostInternalEvent, "DSIPostInternalEvent"),
        SYM(TimedSend, "DSITimedSend"),
#undef SYM
    };
    void *dl = NULL;
    unsigned i;
    for (i = 0; i < sizeof kPaths / sizeof kPaths[0] && !dl; i++) dl = dlopen(kPaths[i], RTLD_NOW | RTLD_GLOBAL);
    if (!dl) { fprintf(stderr, "sim-most: the unit's DSI library does not load: %s\n", dlerror()); return 0; }
    for (i = 0; i < sizeof kSyms / sizeof kSyms[0]; i++) {
        void *p = dlsym(dl, kSyms[i].name);
        if (!p) { fprintf(stderr, "sim-most: %s missing from the DSI library\n", kSyms[i].name); return 0; }
        memcpy((char *)&D + kSyms[i].at, &p, sizeof p);
    }
    return 1;
}

int main(int argc, char **argv) {
    pthread_t tid;
    int c, rc;

#ifndef __X86__
    {
        const char *name = strrchr(argv[0], '/');
        if (!strcmp(name ? name + 1 : argv[0], "audioconn")) return audioconn_main(argc, argv);
    }
#endif
    if (argc >= 2 && !strcmp(argv[1], "ctl")) return ctl_client(argc - 2, argv + 2);

    S.device_id = 0x0100;
    S.comm_state = 1;
    while ((c = getopt(argc, argv, "d:q")) != -1) {
        if (c == 'd') S.device_id = (uint16_t)strtoul(optarg, NULL, 16);
        else if (c == 'q') S.quiet = 1;
        else { fprintf(stderr, "usage: sim-most [-d <device id>] [-q] | sim-most ctl <command>\n"); return 2; }
    }
    if (!load_dsi()) return 1;
    {
        /* SystemFunctions (D1.02) PowerStateDetailed: full on, the driver in the car. */
        static const uint8_t kFullOn[] = { 0x63 };
        static const uint8_t kRest[7] = { 0, 0, 0, 0, 0, 0, 0 };
        static const uint8_t kKnob[8] = { 0, 0, 100, 0, 0, 0, 0, 0 };
        static const uint8_t kMonitorOn[] = { 0x01 };
        /* PowerState (430): full on, the user in the car, as 434 says; iDrive asks every 16 s. */
        static const uint8_t kPowerOn[] = { 0x03 };
        /* Vehicle (05.00) TerminalStatus (21F): ignition on (terminal 15). The first byte is
         * the terminal (6, 7 off; 8, 9 R; 10, 12 15; 13 50). Without it iDrive keeps the
         * terminal off and My Vehicle's rows say "Function currently not available". */
        static const uint8_t kTerminal15[] = { 0x0a, 0x00, 0x00 };
        car_store(0xd1, 0x02, 0x434, kFullOn, sizeof kFullOn, NULL);
        car_store(0xd1, 0x02, 0x430, kPowerOn, sizeof kPowerOn, NULL);
        car_store(0x05, 0x00, 0x21f, kTerminal15, sizeof kTerminal15, NULL);
        /* UserMonitorControl: the display is there. Without it iDrive keeps its picture as it
         * is and a key only asks for the display. */
        car_store(0xd1, 0x02, 0x432, kMonitorOn, sizeof kMonitorOn, NULL);
        /* Vehicle (05.00) CarSpeed (221): u16, 1/64 km/h (car data driving.speedActual):
         * standing still. Climate (71.00) TemperatureExterior (256): u8, half degrees from
         * -40 (sensors.temperatureExterior; FF none): 20 °C. */
        static const uint8_t kStill[] = { 0x00, 0x00 };
        static const uint8_t kOutside[] = { 0x78 };
        car_store(0x05, 0x00, 0x221, kStill, sizeof kStill, NULL);
        car_store(0x71, 0x00, 0x256, kOutside, sizeof kOutside, NULL);
        /* The controller at rest: its knob (C46) and its keys (C47); the older one's
         * (C10, C20). */
#ifdef __X86__
        static const uint8_t kCcsKnob[7] = { 0, 0, 0, 0, 100, 0x1e, 0 };
        (void)kKnob; (void)kRest;
        car_store(0xe5, 0x01, 0xc10, kCcsKnob, sizeof kCcsKnob, NULL);
        car_store(0xe5, 0x01, 0xc20, kRest, 7, NULL);
#else
        car_store(0xe5, 0x03, 0xc46, kKnob, sizeof kKnob, NULL);
        car_store(0xe5, 0x03, 0xc47, kRest, 7, NULL);
#endif
    }
    {
        /* The cluster (E0.00): its time of day (ShowTimeDate), and the trip computer's
         * averages (BordcomputerAverage, 509: five words, then two codes iDrive needs
         * non-zero to show them; tenths. Words 2 and 3 are average speeds, 4 and 5
         * consumptions: the On-board computer shows 2 and 4, the My Vehicle tile 3 and 5):
         * 48.5 km/h, 7.4 l/100 km. */
        static const uint8_t kAverage[12] = { 0x00, 0x01, 0x01, 0xe5, 0x01, 0xe5, 0x00, 0x4a, 0x00, 0x4a, 0x01, 0x01 };
        uint8_t now[11];
        car_store(0xe0, 0x00, 0x515, now, car_time(now), NULL);
        car_store(0xe0, 0x00, 0x509, kAverage, sizeof kAverage, NULL);
    }
#ifndef __X86__
    conn_init();
#endif

    D.Init();
    D.ServerInit(&S.dsi, "DSYSMOSTServer", MOST_ROLE, 4, MOST_MINOR);
    S.dsi.write_attribute = lib_write_attribute;
    S.dsi.process_request = most_process_request;
    S.dsi.internal_event = most_internal_event;
    S.dsi.get_response = most_get_response;
    signal(SIGTERM, on_term);
    signal(SIGINT, on_term);
    pthread_create(&tid, NULL, ctl_thread, NULL);
    pthread_create(&tid, NULL, sender_thread, NULL);
    pthread_create(&tid, NULL, clock_thread, NULL);

    logf_("sim-most: %s %d.%d, device %04X", S.dsi.name, S.dsi.major, S.dsi.minor, S.device_id);
    rc = D.ServerRun(&S.dsi);
    logf_("sim-most: server ended (%d)", rc);
    D.ServerFree(&S.dsi);
    return rc == 0 ? 0 : 1;
}
