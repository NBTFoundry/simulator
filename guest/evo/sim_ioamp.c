/* SPDX-License-Identifier: MPL-2.0 */
/*
 * sim-ioamp: the simulator's stand-in for the unit's audio router (io-amp). Serves
 * /dev/io-amp/<input> (input_stereo_0..3 and any other input name) to the unit's own
 * A2I client library, unmodified: iDrive's media player, dev-libasound (and through it
 * every libasound program) and NBT Manager's native audio play into it as in the car.
 * What the inputs play is mixed at 44100 Hz stereo and goes to the host through the
 * ivshmem ring (common/sim_audio_proto.h), where the simulator's window plays it.
 *
 * The A2I protocol as the client library uses it (manager docs/head-unit-interfaces.md):
 * every call is a devctl on the input's file descriptor; the PCM is in a shared memory
 * object this server creates, cut into equal buffers; each buffer written comes with
 * an event, delivered back once the buffer has played, one per buffer and in order.
 * Buffers are queued until the stream is started and consumed in real time from then.
 *
 *   sim-ioamp [-v]          log to stderr (-v: every call)
 *   sim-ioamp status        the inputs open now, from /dev/io-amp/.status (cat works too)
 *
 * An input is heard while the car has its audio connection built (common/sim_conn_proto.h,
 * the state from sim-most), as in a car: without it the buffers play and come back in time,
 * into silence. Where no sim-most runs, and for an input no known connection plays, all is
 * heard.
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
#include <sys/mman.h>
#include <sys/neutrino.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

struct stream;
#define IOFUNC_OCB_T struct stream
#include <sys/iofunc.h>
#include <sys/dispatch.h>
#include <sys/resmgr.h>

#include "sim_audio_proto.h"
#include "sim_conn_proto.h"

#define IVSHMEM_VENDOR 0x1af4u
#define IVSHMEM_DEVICE 0x1110u

/* The client's devctl codes (class 0x11); their size bits always say 4: the real
 * length is the devctl's nbytes. */
#define A2I_REQUEST_SHMOBJ   0xC0041114u
#define A2I_DELETE_SHMOBJ    0x80041116u
#define A2I_SET_FORMAT       0x80041117u
#define A2I_SET_SHM_DEVICE   0x80041118u
#define A2I_WRITE_TRANSFER   0x80041119u
#define A2I_CLEAR_SHMOBJ     0x8004111Bu
#define A2I_SET_COID         0x8004111Cu
#define A2I_START_STOP       0x8004111Eu
#define A2I_DRAIN            0x80041120u
#define A2I_PAUSE_RESUME     0x80041122u
#define A2I_GET_POSITION     0x40041123u
#define A2I_GET_DEVICE_INFO  0x40041124u
#define A2I_GET_VERSION      0x40041125u
#define A2I_VERSION          0x02000000u

#define QUEUE_MAX 256
#define TICK_NS   5000000L   /* the mixer's period */
#define BLOCK_MAX 1024       /* frames mixed at once */

struct record {
    int rcvid;
    struct sigevent event;
    uint32_t offset, size;
};

struct stream {
    iofunc_ocb_t hdr;          /* first: the resource manager's part */
    struct stream *next;
    char name[48];
    uint32_t mem_id;
    char shm_name[64];
    uint8_t *map;
    uint32_t map_size;
    int format;                /* 0 s16, 1 s24 (low 3 bytes of 4), 2 float, 3 s32 */
    int channels, rate;
    int started, paused;
    struct record queue[QUEUE_MAX];
    int head, count;
    uint32_t used;             /* bytes of the head record played */
    uint32_t step, frac;       /* source frames per output frame, 16.16 */
    uint64_t played;           /* bytes */
    unsigned writes, underruns;
    int starved;
    int heard;                 /* by the connections built now (sim_input_heard) */
    uint64_t heard_loud, unheard_loud;   /* frames louder than 64, played and not */
};

static pthread_mutex_t g_lock = PTHREAD_MUTEX_INITIALIZER;
static struct stream *g_streams;
static uint32_t g_next_id = 1;
static SimAudioRing *g_ring;
static const SimConnections *g_conns;
static int g_verbose;
static uint64_t g_closed_heard, g_closed_unheard;   /* of the inputs closed since the start */
static iofunc_attr_t g_dir_attr, g_input_attr, g_status_attr;

static void logf_(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}

static int rate_of_code(uint32_t code) {
    static const int kRates[16] = { 8000, 11025, 12000, 16000, 22050, 24000, 32000, 37800,
                                    44100, 48000, 64000, 88200, 96000, 128000, 176400, 192000 };
    if ((code & 0xF0000000u) != 0x90000000u) return 0;
    return kRates[(code >> 8) & 0xf];
}

static int sample_bytes(int format) { return format == 0 ? 2 : 4; }

/* Hands every queued buffer back, in order (CLEAR, DRAIN, DELETE, close). */
static void release_all(struct stream *s) {
    while (s->count > 0) {
        struct record *r = &s->queue[s->head];
        MsgDeliverEvent(r->rcvid, &r->event);
        s->head = (s->head + 1) % QUEUE_MAX;
        s->count--;
    }
    s->used = 0;
}

static void drop_shm(struct stream *s) {
    if (s->map) munmap(s->map, s->map_size);
    if (s->shm_name[0]) shm_unlink(s->shm_name);
    s->map = NULL;
    s->shm_name[0] = 0;
    s->mem_id = 0;
}

/* One source frame of the head record as two 16-bit samples. */
static void source_frame(const struct stream *s, int32_t *l, int32_t *r) {
    const struct record *rec = &s->queue[s->head];
    const uint8_t *p = s->map + rec->offset + s->used;
    int32_t v[2] = { 0, 0 };
    int ch = s->channels < 2 ? s->channels : 2;
    for (int c = 0; c < ch; c++) {
        switch (s->format) {
        case 0: { int16_t x; memcpy(&x, p + c * 2, 2); v[c] = x; break; }
        case 1: case 3: { int32_t x; memcpy(&x, p + c * 4, 4); v[c] = s->format == 1 ? x >> 8 : x >> 16; break; }
        case 2: { float x; memcpy(&x, p + c * 4, 4); v[c] = (int32_t)(x * 32767.0f); break; }
        }
    }
    *l = v[0];
    *r = s->channels == 1 ? v[0] : v[1];
}

/* Moves one source frame on; the head buffer goes back to its client once played. */
static void source_advance(struct stream *s) {
    uint32_t fb = (uint32_t)(sample_bytes(s->format) * s->channels);
    struct record *rec = &s->queue[s->head];
    s->used += fb;
    s->played += fb;
    if (s->used + fb > rec->size) {
        MsgDeliverEvent(rec->rcvid, &rec->event);
        s->head = (s->head + 1) % QUEUE_MAX;
        s->count--;
        s->used = 0;
    }
}

/* sim-most starts beside us: its table is looked for until it is there. */
static void map_connections(void) {
    int fd = shm_open(SIM_CONN_SHM, O_RDONLY, 0);
    struct stat st;
    void *p;
    if (fd == -1) return;
    if (fstat(fd, &st) == 0 && st.st_size >= (off_t)sizeof(SimConnections)) {
        p = mmap(NULL, sizeof(SimConnections), PROT_READ, MAP_SHARED, fd, 0);
        if (p != MAP_FAILED && ((const SimConnections *)p)->magic == SIM_CONN_MAGIC) g_conns = p;
        else if (p != MAP_FAILED) munmap(p, sizeof(SimConnections));
    }
    close(fd);
}

/* Which inputs are heard now (g_lock held); as before while sim-most is writing. */
static void follow_connections(void) {
    uint16_t id[SIM_CONN_MAX];
    uint32_t seq, count;
    if (!g_conns) return;
    seq = g_conns->seq;
    __sync_synchronize();
    count = g_conns->count;
    if (count > SIM_CONN_MAX) return;
    for (uint32_t i = 0; i < count; i++) id[i] = g_conns->id[i];
    __sync_synchronize();
    if ((seq & 1) || seq != g_conns->seq) return;
    for (struct stream *s = g_streams; s; s = s->next) {
        int heard = sim_input_heard(s->name, id, (int)count) != 0;
        if (heard != s->heard && s->name[0] && s->started)
            logf_("sim-ioamp: %s %s", s->name, heard ? "heard" : "not heard: its connection is not built, or interrupted");
        s->heard = heard;
    }
}

/* Mixes n frames of every playing input; 1 when any had something to play. An input that is
 * not heard plays as the others, into nothing. */
static int mix(int32_t *acc, int n) {
    int any = 0;
    memset(acc, 0, sizeof(int32_t) * 2 * (size_t)n);
    for (struct stream *s = g_streams; s; s = s->next) {
        if (!s->started || s->paused || !s->map || s->channels <= 0 || s->rate <= 0) continue;
        if (s->count == 0) {
            if (s->played && !s->starved) s->underruns++;
            s->starved = 1;
            continue;
        }
        s->starved = 0;
        any = 1;
        for (int i = 0; i < n && s->count > 0; i++) {
            int32_t l, r;
            source_frame(s, &l, &r);
            int loud = l > 64 || l < -64 || r > 64 || r < -64;
            if (s->heard) {
                acc[2 * i] += l;
                acc[2 * i + 1] += r;
                s->heard_loud += (uint64_t)loud;
            } else {
                s->unheard_loud += (uint64_t)loud;
            }
            s->frac += s->step;
            while (s->frac >= 0x10000u && s->count > 0) {
                s->frac -= 0x10000u;
                source_advance(s);
            }
        }
    }
    return any;
}

static void ring_write(const int32_t *acc, int n, int inputs) {
    if (!g_ring) return;
    uint32_t w = g_ring->write_frames;
    for (int i = 0; i < n; i++) {
        uint32_t at = ((w + (uint32_t)i) % SIM_AUDIO_FRAMES) * 2;
        for (int c = 0; c < 2; c++) {
            int32_t v = acc[2 * i + c];
            g_ring->data[at + c] = (int16_t)(v > 32767 ? 32767 : v < -32768 ? -32768 : v);
        }
    }
    __sync_synchronize();
    g_ring->write_frames = w + (uint32_t)n;
    g_ring->inputs = (uint32_t)inputs;
}

static void *mixer_thread(void *arg) {
    static int32_t acc[BLOCK_MAX * 2];
    struct timespec t0, now, tick = { 0, TICK_NS };
    uint64_t done = 0, looked = ~0ull;
    (void)arg;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    for (;;) {
        nanosleep(&tick, NULL);
        clock_gettime(CLOCK_MONOTONIC, &now);
        uint64_t ns = (uint64_t)(now.tv_sec - t0.tv_sec) * 1000000000ull + (uint64_t)now.tv_nsec -
                      (uint64_t)t0.tv_nsec;
        uint64_t due = ns * SIM_AUDIO_RATE / 1000000000ull;
        if (due - done > SIM_AUDIO_RATE / 5) done = due - SIM_AUDIO_RATE / 5; /* stalled: skip */
        if (!g_conns && due / (SIM_AUDIO_RATE / 4) != looked) {
            looked = due / (SIM_AUDIO_RATE / 4);
            map_connections();
        }
        while (done < due) {
            int n = due - done > BLOCK_MAX ? BLOCK_MAX : (int)(due - done);
            pthread_mutex_lock(&g_lock);
            follow_connections();
            int inputs = 0;
            for (struct stream *s = g_streams; s; s = s->next)
                if (s->started && !s->paused && s->count && s->heard) inputs++;
            if (mix(acc, n)) ring_write(acc, n, inputs);
            else if (g_ring) g_ring->inputs = 0;
            pthread_mutex_unlock(&g_lock);
            done += (uint64_t)n;
        }
    }
    return NULL;
}

static void map_ring(void) {
    if (ThreadCtl(_NTO_TCTL_IO, 0) == -1) return;
    if (pci_attach(0) == -1) return;
    unsigned bus = 0, devfunc = 0;
    if (pci_find_device(IVSHMEM_DEVICE, IVSHMEM_VENDOR, 0, &bus, &devfunc) != PCI_SUCCESS) return;
    struct pci_dev_info info;
    memset(&info, 0, sizeof info);
    info.BusNumber = (uint8_t)bus;
    info.DevFunc = (uint8_t)devfunc;
    if (!pci_attach_device(NULL, PCI_SHARE | PCI_SEARCH_BUSDEV | PCI_INIT_ALL, 0, &info)) return;
    uint64_t bar2 = info.CpuBaseAddress[2] & ~0xfULL;
    if (bar2 == 0 || info.BaseAddressSize[2] < SIM_GPU_BAR2_SIZE) return;
    void *p = mmap_device_memory(NULL, sizeof(SimAudioRing), PROT_READ | PROT_WRITE | PROT_NOCACHE,
                                 0, bar2 + SIM_AUDIO_OFF);
    if (p == MAP_FAILED) return;
    g_ring = (SimAudioRing *)p;
    g_ring->magic = SIM_AUDIO_MAGIC;
    g_ring->version = SIM_AUDIO_VERSION;
    g_ring->rate = SIM_AUDIO_RATE;
    g_ring->channels = SIM_AUDIO_CHANNELS;
    g_ring->frames = SIM_AUDIO_FRAMES;
    g_ring->inputs = 0;
}

static int reply_data(resmgr_context_t *ctp, io_devctl_t *msg, int n) {
    memset(&msg->o, 0, sizeof msg->o);
    msg->o.nbytes = n;
    return _RESMGR_PTR(ctp, &msg->o, sizeof msg->o + (size_t)n);
}

static int a2i_devctl(resmgr_context_t *ctp, io_devctl_t *msg, struct stream *s) {
    int sts = iofunc_devctl_default(ctp, msg, &s->hdr);
    if (sts != (int)_RESMGR_DEFAULT) return sts;
    uint32_t dcmd = (uint32_t)msg->i.dcmd;
    uint32_t nbytes = msg->i.nbytes;
    uint8_t *data = _DEVCTL_DATA(msg->i);
    uint32_t w[26];
    if (s->name[0] == 0) return ENOTTY;
    /* Data comes with the call only for codes that send some (__DIOT, __DIOTF). */
    int sent = (dcmd & 0x80000000u) != 0;
    if (nbytes > sizeof w || (sent && sizeof msg->i + nbytes > (size_t)ctp->info.msglen)) return EINVAL;
    memset(w, 0, sizeof w);
    if (sent) memcpy(w, data, nbytes);
    if (g_verbose && dcmd != A2I_WRITE_TRANSFER) logf_("sim-ioamp: %s devctl 0x%08x (%u bytes)", s->name, dcmd, nbytes);
    pthread_mutex_lock(&g_lock);
    int rc = EOK, out = 0;
    switch (dcmd) {
    case A2I_GET_VERSION:
        memset(data, 0, 24);
        w[0] = A2I_VERSION; w[1] = 0; w[2] = 2; w[3] = 256; w[4] = w[5] = 0;
        memcpy(data, w, 24);
        out = 24;
        break;
    case A2I_REQUEST_SHMOBJ: {
        if (nbytes < 80 || w[0] == 0 || w[0] > 16u << 20 || s->mem_id) { rc = EINVAL; break; }
        uint32_t size = (w[0] + 4095u) & ~4095u;
        uint32_t id = g_next_id++;
        snprintf(s->shm_name, sizeof s->shm_name, "/sim-ioamp-%u", id);
        shm_unlink(s->shm_name);
        int fd = shm_open(s->shm_name, O_RDWR | O_CREAT | O_EXCL, 0666);
        if (fd < 0 || ftruncate(fd, size) != 0) { rc = errno; if (fd >= 0) close(fd); s->shm_name[0] = 0; break; }
        s->map = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
        close(fd);
        if (s->map == MAP_FAILED) { rc = errno; s->map = NULL; shm_unlink(s->shm_name); s->shm_name[0] = 0; break; }
        s->map_size = size;
        s->mem_id = id;
        memset(data + 8, 0, 64);
        strcpy((char *)data + 8, s->shm_name);
        memcpy(data + 0x48, &id, 4);
        out = 80;
        break;
    }
    case A2I_SET_SHM_DEVICE:
    case A2I_SET_COID:
        break;
    case A2I_SET_FORMAT:
        if (nbytes < 20) { rc = EINVAL; break; }
        s->format = (int)w[2];
        s->channels = (int)w[3];
        s->rate = rate_of_code(w[4]);
        if (s->rate == 0 || s->channels < 1 || s->channels > 8 || s->format < 0 || s->format > 3) { rc = EINVAL; break; }
        s->step = (uint32_t)(((uint64_t)s->rate << 16) / SIM_AUDIO_RATE);
        logf_("sim-ioamp: %s opened by pid %d: %d Hz, %d channels, format %d", s->name,
              ctp->info.pid, s->rate, s->channels, s->format);
        break;
    case A2I_WRITE_TRANSFER: {
        if (nbytes < 48 || !s->map) { rc = EINVAL; break; }
        uint32_t off = w[10], size = w[11];
        if (size == 0 || off > s->map_size || size > s->map_size - off || s->count == QUEUE_MAX) { rc = EINVAL; break; }
        struct record *r = &s->queue[(s->head + s->count) % QUEUE_MAX];
        r->rcvid = ctp->rcvid;
        memcpy(&r->event, data + 16, sizeof r->event);
        r->offset = off;
        r->size = size;
        s->count++;
        s->writes++;
        break;
    }
    case A2I_START_STOP:
        s->started = nbytes >= 4 && w[0] == 1;
        if (g_verbose) logf_("sim-ioamp: %s %s, %d queued", s->name, s->started ? "started" : "stopped", s->count);
        break;
    case A2I_PAUSE_RESUME:
        s->paused = nbytes >= 4 && w[0] == 0;
        break;
    case A2I_CLEAR_SHMOBJ:
    case A2I_DRAIN:
        release_all(s);
        break;
    case A2I_DELETE_SHMOBJ:
        release_all(s);
        drop_shm(s);
        break;
    case A2I_GET_POSITION:
        memcpy(data, &s->played, 8);
        out = 8;
        break;
    case A2I_GET_DEVICE_INFO:
        memset(data, 0, 40);
        w[0] = 0; w[1] = 2; w[2] = 256;
        memcpy(data, w, 12);
        out = 40;
        break;
    default:
        rc = ENOSYS;
    }
    pthread_mutex_unlock(&g_lock);
    if (rc != EOK) {
        logf_("sim-ioamp: %s devctl 0x%08x refused (%d)", s->name, dcmd, rc);
        return rc;
    }
    return reply_data(ctp, msg, out);
}

static int status_text(char *buf, int len) {
    int n = snprintf(buf, (size_t)len, "ring %s\n", g_ring ? "mapped" : "missing (no host audio)");
    pthread_mutex_lock(&g_lock);
    for (struct stream *s = g_streams; s && n < len; s = s->next)
        n += snprintf(buf + n, (size_t)(len - n), "%s: %d Hz x%d fmt %d, %s, %d queued, %u writes, %llu bytes, %u underruns, %s, loud %llu heard %llu not\n",
                      s->name, s->rate, s->channels, s->format, s->started ? (s->paused ? "paused" : "started") : "stopped",
                      s->count, s->writes, (unsigned long long)s->played, s->underruns, s->heard ? "heard" : "not heard",
                      (unsigned long long)s->heard_loud, (unsigned long long)s->unheard_loud);
    if (n < len) n += snprintf(buf + n, (size_t)(len - n), "closed: loud %llu heard %llu not\n",
                               (unsigned long long)g_closed_heard, (unsigned long long)g_closed_unheard);
    pthread_mutex_unlock(&g_lock);
    return n < len ? n : len;
}

static int io_read(resmgr_context_t *ctp, io_read_t *msg, struct stream *s) {
    char buf[2048];
    int sts = iofunc_read_verify(ctp, msg, &s->hdr, NULL);
    if (sts != EOK) return sts;
    if (s->name[0] != 0) return EBADF;
    if (S_ISDIR(s->hdr.attr->mode)) {          /* the directory lists nothing */
        _IO_SET_READ_NBYTES(ctp, 0);
        return _RESMGR_NPARTS(0);
    }
    int len = status_text(buf, sizeof buf);
    int at = (int)s->hdr.offset;
    int n = at >= len ? 0 : len - at;
    if (n > (int)msg->i.nbytes) n = (int)msg->i.nbytes;
    s->hdr.offset += n;
    MsgReply(ctp->rcvid, n, buf + at, (size_t)n);
    return _RESMGR_NOREPLY;
}

static int io_open(resmgr_context_t *ctp, io_open_t *msg, RESMGR_HANDLE_T *handle, void *extra) {
    const char *path = msg->connect.path;
    iofunc_attr_t *attr;
    (void)handle; (void)extra;
    if (path[0] == 0) attr = &g_dir_attr;
    else if (strcmp(path, ".status") == 0) attr = &g_status_attr;
    else if (strchr(path, '/') == NULL && strlen(path) < sizeof ((struct stream *)0)->name) attr = &g_input_attr;
    else return ENOENT;
    int sts = iofunc_open(ctp, msg, attr, NULL, NULL);
    if (sts != EOK) return sts;
    struct stream *s = calloc(1, sizeof *s);
    if (!s) return ENOMEM;
    s->heard = 1;
    if (attr == &g_input_attr) strcpy(s->name, path);
    if ((sts = iofunc_ocb_attach(ctp, msg, &s->hdr, attr, NULL)) != EOK) { free(s); return sts; }
    if (s->name[0]) {
        pthread_mutex_lock(&g_lock);
        s->next = g_streams;
        g_streams = s;
        pthread_mutex_unlock(&g_lock);
    }
    return EOK;
}

static int io_close_ocb(resmgr_context_t *ctp, void *reserved, struct stream *s) {
    (void)reserved;
    pthread_mutex_lock(&g_lock);
    if (s->name[0]) {
        struct stream **p = &g_streams;
        while (*p && *p != s) p = &(*p)->next;
        if (*p) *p = s->next;
        release_all(s);
        drop_shm(s);
        g_closed_heard += s->heard_loud;
        g_closed_unheard += s->unheard_loud;
        if (s->writes) logf_("sim-ioamp: %s closed: %u buffers, %llu bytes, %u underruns, loud frames %llu heard %llu not",
                             s->name, s->writes, (unsigned long long)s->played, s->underruns,
                             (unsigned long long)s->heard_loud, (unsigned long long)s->unheard_loud);
    }
    pthread_mutex_unlock(&g_lock);
    iofunc_ocb_detach(ctp, &s->hdr);
    free(s);
    return EOK;
}

int main(int argc, char **argv) {
    if (argc > 1 && strcmp(argv[1], "status") == 0) {
        char buf[2048];
        int fd = open("/dev/io-amp/.status", O_RDONLY), n;
        if (fd < 0) { perror("sim-ioamp: /dev/io-amp/.status"); return 1; }
        while ((n = (int)read(fd, buf, sizeof buf)) > 0) fwrite(buf, 1, (size_t)n, stdout);
        close(fd);
        return 0;
    }
    if (argc > 1 && strcmp(argv[1], "-v") == 0) g_verbose = 1;
    map_ring();
    logf_("sim-ioamp: %s", g_ring ? "host ring mapped" : "no ivshmem: inputs play into nothing");

    dispatch_t *dpp = dispatch_create();
    resmgr_attr_t rattr;
    static resmgr_connect_funcs_t cfuncs;
    static resmgr_io_funcs_t iofuncs;
    memset(&rattr, 0, sizeof rattr);
    rattr.nparts_max = 1;
    rattr.msg_max_size = 2048;
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cfuncs, _RESMGR_IO_NFUNCS, &iofuncs);
    cfuncs.open = io_open;
    iofuncs.devctl = a2i_devctl;
    iofuncs.read = io_read;
    iofuncs.close_ocb = io_close_ocb;
    iofunc_attr_init(&g_dir_attr, S_IFDIR | 0755, NULL, NULL);
    iofunc_attr_init(&g_input_attr, S_IFCHR | 0666, NULL, NULL);
    iofunc_attr_init(&g_status_attr, S_IFREG | 0444, NULL, NULL);
    if (resmgr_attach(dpp, &rattr, "/dev/io-amp", _FTYPE_ANY, _RESMGR_FLAG_DIR, &cfuncs, &iofuncs,
                      &g_dir_attr) == -1) {
        perror("sim-ioamp: resmgr_attach /dev/io-amp");
        return 1;
    }
    /* The mixer keeps time above iDrive and the applications (10), as the unit's audio does. */
    pthread_t tid;
    pthread_attr_t pattr;
    struct sched_param sp;
    pthread_attr_init(&pattr);
    pthread_attr_setinheritsched(&pattr, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&pattr, SCHED_RR);
    memset(&sp, 0, sizeof sp);
    sp.sched_priority = 21;
    pthread_attr_setschedparam(&pattr, &sp);
    if (pthread_create(&tid, &pattr, mixer_thread, NULL) != 0) pthread_create(&tid, NULL, mixer_thread, NULL);
    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    for (;;) {
        if ((ctp = dispatch_block(ctp)) == NULL) { perror("sim-ioamp: dispatch_block"); return 1; }
        dispatch_handler(ctp);
    }
}
