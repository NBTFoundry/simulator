/* SPDX-License-Identifier: MPL-2.0 */
/*
 * The EntryNav2's MOST bus and the car on it (libsimcar.so): a plugin of the unit's vmostd,
 * which carries every message of the unit's programs and hands the ones for other devices
 * to its plugin. On the unit that is vmostpluginimc, with the second processor and the bus
 * behind it; here it is this file, named in vmostd.conf.
 *
 * It is the bus's network master, which tells the unit that the bus works and which FBlocks
 * it has, and the car (guest/common/car_model.h). Commands come on /run/nbt-sim/car, one a
 * connection, from `sim-most` (sim_most_ctl.c), with the words of the other units' sim-most:
 *
 *   status | turn <steps> | push [down|up] | tilt <way> | key menu|back|option [down|up]
 *   set <fblock> <inst> <function> [<bytes>...] | send <fblock> <inst> <function> <op> [<bytes>...]
 *   clock <seconds> | quiet 0|1 | reverse on|off | call ring [<name>]|accept|end
 *
 * All of it runs on vmostd's one thread, in its GLib main loop. Messages to the unit are
 * queued and delivered from there: a Send is still inside vmostd's own delivery.
 */
#include <ctype.h>
#include <errno.h>
#include <stdarg.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

#include "car_model.h"

#define CONTROL "/run/nbt-sim/car"
#define UNIT_NODE 0x0100
#define UNIT_GROUP 0x03c8
#define CAR_NODE 0x0101
#define MASTER_NODE 0x0400
#define NETWORK_MASTER 0x02
#define CONFIGURATION 0xa00
#define CENTRAL_REGISTRY 0xa01
#define NET_BLOCK 0x01
#define FBLOCK_IDS 0x000

/* ---- vmostd's plugin interface, as its own dummy plugin uses it ---- */
struct vmost_msg {
    uint16_t device;
    uint8_t  fblock, inst;
    uint16_t fn;
    uint32_t op;
    uint16_t len;
    uint8_t *data;
    uint32_t channel;  /* 0: control */
};
enum { EVENT_BUS_DOWN, EVENT_BUS_UP, EVENT_POSITION };

struct vmost_plugin {
    const char *name, *description, *version;
    int (*init)(int (*receive)(const struct vmost_msg *), void (*event)(int), int (*congestion)(void));
    int (*deinit)(void);
    int (*send)(const struct vmost_msg *);
    int (*address)(int kind, uint16_t *address);
    int (*network)(int kind, int unused, uint8_t *value);
    int (*ioctl)(int command, void *in, void *out);
    int (*configuration)(uint32_t *ok);
    int (*flush)(uint16_t device, uint8_t fblock, uint8_t inst, uint16_t fn, uint32_t op);
};

/* ---- GLib's main loop: vmostd's ---- */
extern unsigned g_idle_add(int (*fn)(void *), void *data);
extern unsigned g_timeout_add(unsigned ms, int (*fn)(void *), void *data);
extern void *g_io_channel_unix_new(int fd);
extern unsigned g_io_add_watch(void *channel, int condition, int (*fn)(void *, int, void *), void *data);

struct queued { struct queued *next; struct vmost_msg msg; uint8_t data[]; };

static struct {
    int (*receive)(const struct vmost_msg *);
    void (*event)(int);
    struct queued *first, **last;
    uint32_t up;
    uint8_t own[64];  /* the unit's FBlocks, as it announced them: FBlock, instance */
    int nown;
    int quiet, clock_by_hand;
    unsigned lines, to_unit, from_unit, unanswered;
} S = { .last = &S.first };

static void logf_(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void logf_(const char *fmt, ...) {
    static FILE *log;
    struct timespec now;
    va_list ap;
    if (S.quiet || S.lines++ > 100000) return;  /* /tmp is memory */
    if (!log && !(log = fopen("/tmp/nbt-sim/car.log", "we"))) return;
    clock_gettime(CLOCK_MONOTONIC, &now);
    fprintf(log, "%5ld.%03ld ", (long)now.tv_sec, now.tv_nsec / 1000000);
    va_start(ap, fmt);
    vfprintf(log, fmt, ap);
    va_end(ap);
    fputc('\n', log);
    fflush(log);
}

static int deliver(void *unused) {
    struct queued *q = S.first;
    (void)unused;
    if (!q) return 0;
    if (!(S.first = q->next)) S.last = &S.first;
    S.to_unit++;
    S.receive(&q->msg);
    free(q);
    return S.first != NULL;
}

static void to_unit(uint16_t from, uint8_t fblock, uint8_t inst, uint16_t fn, uint8_t op, const uint8_t *data, int len) {
    struct most_msg m = { .src = from, .dst = UNIT_NODE, .fblock = fblock, .inst = inst, .fn = fn, .op = op,
                          .len = len, .data = (uint8_t *)data };
    struct queued *q = malloc(sizeof *q + (size_t)len);
    char text[160];
    if (!q) return;
    describe(text, sizeof text, &m);
    logf_("%s", text);
    q->next = NULL;
    q->msg = (struct vmost_msg){ from, fblock, inst, fn, op, (uint16_t)len, q->data, 0 };
    memcpy(q->data, data, (size_t)len);
    if (!S.first) g_idle_add(deliver, NULL);
    *S.last = q;
    S.last = &q->next;
}

/* ---- the network master ---- */
static void configuration(void) {
    static const uint8_t kOk[] = { 1 };
    to_unit(MASTER_NODE, NETWORK_MASTER, 0, CONFIGURATION, 0xc, kOk, sizeof kOk);
}

static void registry(void) {
    uint8_t list[4 * (CAR_VALUES + 1) + 2 * sizeof S.own];
    int n = 0, i, j;
    for (i = 0; i + 1 < S.nown; i += 2) {
        list[n++] = UNIT_NODE >> 8; list[n++] = UNIT_NODE & 0xff;
        list[n++] = S.own[i]; list[n++] = S.own[i + 1];
    }
    for (i = 0; i < Car.nvalues; i++) {
        for (j = 0; j < i; j++)
            if (Car.values[j].fblock == Car.values[i].fblock && Car.values[j].inst == Car.values[i].inst) break;
        if (j < i) continue;
        list[n++] = CAR_NODE >> 8; list[n++] = CAR_NODE & 0xff;
        list[n++] = Car.values[i].fblock; list[n++] = Car.values[i].inst;
    }
    to_unit(MASTER_NODE, NETWORK_MASTER, 0, CENTRAL_REGISTRY, 0xc, list, n);
}

/* ---- the car ---- */
static void car_report(void *to, const struct car_value *v) {
    (void)to;
    to_unit(CAR_NODE, v->fblock, v->inst, v->fn, 0xc, v->data, v->len);
}

static void car_sound(void *to, uint16_t id, int on) { (void)to; (void)id; (void)on; }  /* no audio connections here */

static int car_store(uint8_t fblock, uint8_t inst, uint16_t fn, const uint8_t *data, int len, struct car_value **out) {
    int i, known = 0;
    for (i = 0; i < Car.nvalues; i++) known |= Car.values[i].fblock == fblock && Car.values[i].inst == inst;
    if (car_put(fblock, inst, fn, data, len, out) < 0) return -1;
    if (!known && S.up) registry();
    return !known;
}

static int second(void *unused) {
    static time_t minute;
    time_t now = time(NULL) / 60;
    uint8_t data[11];
    struct car_value *v = NULL;
    (void)unused;
    if (now == minute || S.clock_by_hand) return 1;
    minute = now;
    if (car_store(0xe0, 0x00, 0x515, data, car_time(data), &v) >= 0) car_report(NULL, v);
    return 1;
}

/* ---- commands ---- */
static int command(char *line, char *out, size_t size) {
    unsigned long v[4 + 64];
    uint8_t data[64];
    char *arg = line + strcspn(line, " \t\n"), *end;
    int n, i, first;
    if (*arg) *arg++ = 0;
    arg += strspn(arg, " \t");
    arg[strcspn(arg, "\n")] = 0;
    if ((n = clock_command(line, arg)) != 0 || (n = controller_command(NULL, line, arg)) != 0 ||
        (n = interrupt_command(NULL, line, arg)) != 0) return n;
    if (!strcmp(line, "status")) {
        int at = snprintf(out, size, "bus %s, %u to the unit, %u from it (%u without an answer)\n", S.up ? "up" : "down",
                          S.to_unit, S.from_unit, S.unanswered);
        for (i = 0; i < Car.nvalues && (size_t)at + 100 < size; i++) {
            const struct car_value *c = &Car.values[i];
            at += snprintf(out + at, size - (size_t)at, "%02X.%02X %03X:", c->fblock, c->inst, c->fn);
            for (n = 0; n < c->len && n < 20; n++) at += snprintf(out + at, size - (size_t)at, " %02X", c->data[n]);
            at += snprintf(out + at, size - (size_t)at, "\n");
        }
        return 1;
    }
    for (n = 0; n < (int)(sizeof v / sizeof v[0]); n++) {
        v[n] = strtoul(arg, &end, 16);
        if (end == arg) break;
        arg = end;
    }
    if (!strcmp(line, "quiet") && n == 1) { S.quiet = v[0] != 0; return 1; }
    first = !strcmp(line, "set") ? 3 : !strcmp(line, "send") ? 4 : 0;
    if (!first || n < first) return -1;
    for (i = first; i < n; i++) data[i - first] = (uint8_t)v[i];
    if (first == 4) {
        to_unit(CAR_NODE, (uint8_t)v[0], (uint8_t)v[1], (uint16_t)v[2], (uint8_t)v[3], data, n - first);
    } else {
        struct car_value *c = NULL;
        if (car_store((uint8_t)v[0], (uint8_t)v[1], (uint16_t)v[2], data, n - first, &c) < 0) return -1;
        if (v[0] == 0xe0 && v[2] == 0x515) S.clock_by_hand = 1;
        car_report(NULL, c);
    }
    return 1;
}

static int on_connect(void *channel, int condition, void *listener) {
    struct timeval limit = { 0, 200000 };
    char line[512], out[8192] = "ok\n";
    int fd = accept((int)(intptr_t)listener, NULL, NULL);
    ssize_t n;
    (void)channel; (void)condition;
    if (fd < 0) return 1;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof limit);
    n = recv(fd, line, sizeof line - 1, 0);
    if (n > 0) {
        line[n] = 0;
        if (command(line, out, sizeof out) < 0) snprintf(out, sizeof out, "sim-most: unknown command or wrong arguments\n");
        send(fd, out, strlen(out), MSG_NOSIGNAL);
    }
    close(fd);
    return 1;
}

static void listen_for_commands(void) {
    struct sockaddr_un at = { .sun_family = AF_UNIX, .sun_path = CONTROL };
    int fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
    unlink(CONTROL);
    if (fd < 0 || bind(fd, (struct sockaddr *)&at, sizeof at) || listen(fd, 8)) {
        logf_("%s: %s", CONTROL, strerror(errno));
        return;
    }
    g_io_add_watch(g_io_channel_unix_new(fd), 1 /* G_IO_IN */, on_connect, (void *)(intptr_t)fd);
}

/* ---- the plugin ---- */
static int bus_up(void *unused) {
    (void)unused;
    S.up = 1;
    S.event(EVENT_POSITION);
    S.event(EVENT_BUS_UP);
    configuration();
    registry();
    return 0;
}

static int car_init(int (*receive)(const struct vmost_msg *), void (*event)(int), int (*congestion)(void)) {
    (void)congestion;
    S.receive = receive;
    S.event = event;
    car_defaults();
    listen_for_commands();
    g_timeout_add(1000, second, NULL);
    g_idle_add(bus_up, NULL);
    return 0;
}

static int car_deinit(void) { return 0; }

static int car_send(const struct vmost_msg *in) {
    struct most_msg m = { .src = UNIT_NODE, .dst = in->device, .fblock = in->fblock, .inst = in->inst,
                          .fn = in->fn & 0xfff, .op = (uint8_t)in->op, .len = in->len, .data = in->data };
    char text[160];
    int what;
    if (in->channel) return 0;
    S.from_unit++;
    if (in->device == UNIT_GROUP)  /* to every device: the unit and the network master too */
        to_unit(UNIT_NODE, in->fblock, in->inst, in->fn, (uint8_t)in->op, in->data, in->len);
    if (m.fblock == NETWORK_MASTER && m.op == 1 && (m.fn == CONFIGURATION || m.fn == CENTRAL_REGISTRY)) {
        if (m.fn == CONFIGURATION) configuration();
        else registry();
        return 0;
    }
    if (in->device == UNIT_GROUP) return 0;
    if (m.fblock == NET_BLOCK && m.fn == FBLOCK_IDS && m.op == 0xc) {
        /* What the unit's programs hold, its language among it: iDrive asks for that by the registry too. */
        S.nown = m.len < (int)sizeof S.own ? m.len : (int)sizeof S.own;
        memcpy(S.own, m.data, (size_t)S.nown);
        describe(text, sizeof text, &m);
        logf_("%s (its FBlocks)", text);
        registry();
        return 0;
    }
    what = car_understands(&m);
    describe(text, sizeof text, &m);
    logf_("%s%s", text, what == CAR_NOT_MINE ? " (nobody)" : what == CAR_NOTHING ? " (no value to give)" : "");
    if (what == CAR_NOT_MINE || what == CAR_NOTHING) S.unanswered++;
    else car_answer(NULL, &m);
    return 0;
}

static int car_address(int kind, uint16_t *address) {
    static const uint16_t kAddress[] = { UNIT_NODE, MASTER_NODE, 0x0020 };  /* node, position, group */
    if (kind < 0 || kind > 2) return 1;
    *address = kAddress[kind];
    return 0;
}

static int car_network(int kind, int unused, uint8_t *value) {
    (void)unused;
    if (kind != 1 && kind != 2) return 9;
    *value = kind == 2 ? 2 : 0;  /* devices on the bus: the unit and the car */
    return 0;
}

static int car_ioctl(int command_, void *in, void *out) { (void)command_; (void)in; (void)out; return 0; }
static int car_configuration(uint32_t *ok) { *ok = S.up; return 0; }
static int car_flush(uint16_t device, uint8_t fblock, uint8_t inst, uint16_t fn, uint32_t op) {
    (void)device; (void)fblock; (void)inst; (void)fn; (void)op;
    return 0;
}

__attribute__((visibility("default"))) const struct vmost_plugin *VmostPluginInterfaceGet(void);
const struct vmost_plugin *VmostPluginInterfaceGet(void) {
    static const struct vmost_plugin kPlugin = {
        "simcar", "The simulator's car", "1", car_init, car_deinit, car_send, car_address, car_network,
        car_ioctl, car_configuration, car_flush,
    };
    return &kPlugin;
}
