/* SPDX-License-Identifier: MPL-2.0 */
/*
 * sim-syset: the settings service of an NBT unit (SysetService.DSYSSystemSettings), read-only.
 *
 * On the car the settings live on the unit's other processor; stage1 here only passes them
 * on, so without that processor nothing answers iDrive when it asks for its coding. This
 * service answers instead: a program logs in with its name ("HMI") and gets its part of the
 * settings, as BMW's own data model library (from the user's firmware) writes it. The coding
 * blocks in it are those of the page /sysetpage (sim-coding).
 *
 * The page: byte 0 = 1; u16 length of the table; the table, {u32 key, u16 length} per item;
 * the items in the table's order. Item 1 + i is block 0x3000 + i: a u16, then its bytes.
 *
 * DSI over QNX messages: a header, 16 bytes of event, the arguments. A client sends a connect
 * request naming its channel; requests go to the server's channel, answers to the client's.
 */
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/iomsg.h>
#include <sys/mman.h>
#include <sys/netmgr.h>
#include <sys/neutrino.h>
#include <unistd.h>

#define PAGE_NAME "/sysetpage"
#define PAGE_SIZE 0x2000
#define BLOCK_FIRST 0x3000
#define BLOCK_COUNT 8
#define BROKER "/srv/servicebroker"
#define SERVICE "SysetService.DSYSSystemSettings"
#define CB_META "_ZN6NSyset12CSysetCbMetaC1ERK9CHBStringRKNS_17CSysetVersionInfoEyjPKhj"

#define OBJECT 64               /* words: more than any of BMW's strings, buffers and streams has */
#define VALUE_WRITE 2           /* a value's access and state */
#define VALUE_SET 1

#define MAX_CLIENTS 32
#define MAX_PACKET 0xfd8        /* of a message, past its header; the rest follows in more messages */

enum { CMD_REQUEST = 7, CMD_RESPONSE = 8, CMD_CONNECT = 9, CMD_DISCONNECT = 10 };
enum { REQUEST = 0x100, REQUEST_NOTIFY = 0x101, REGISTER_NOTIFY = 0x105 };
enum { RESULT_OK = 0x200, RESULT_DATA_OK = 0x202 };
#define LOGIN 0u                /* registerLogin(name) */
#define SETTINGS 0x80000000u    /* informationReceive(operation, settings) */
#define LAST_CHANGE 0xc0000000u /* the attribute LastStoredChangeID */

struct header { uint32_t magic, version, server[2], client[2], command, more, length, spare; };
struct event { uint32_t spare, type, id, sequence; };
struct peer { uint32_t channel[2], pid, node; };        /* the second channel takes what follows a long message */

static struct client { uint32_t id[2]; int coid[2], scoid; uint32_t settings_sequence; } clients[MAX_CLIENTS];
static void *model;             /* the library of the data model */
/* A counted pointer to one of its objects: returned as a class is, in memory; padded, so that C agrees. */
struct pointer { void *to, *pad[3]; };
static struct pointer settings; /* the whole tree */
static struct { void *value; uint32_t size; const uint8_t *uncoded; } blocks[BLOCK_COUNT];

#define say(...) (fprintf(stderr, "sim-syset: " __VA_ARGS__), fputc('\n', stderr))

static unsigned rd16(const uint8_t *p) { return p[0] | (unsigned)p[1] << 8; }

/* The page's content for a block of that many bytes, or NULL. */
static const uint8_t *coded(const uint8_t *page, unsigned block, unsigned length)
{
    unsigned table, i, at;

    if (page[0] != 1 || (table = rd16(page + 1)) % 6 || 3 + table > PAGE_SIZE)
        return NULL;
    for (i = 0, at = 3 + table; i < table / 6; i++) {
        const uint8_t *e = page + 3 + i * 6;
        if (at + rd16(e + 4) > PAGE_SIZE)
            return NULL;
        if (rd16(e) == block + 1 && rd16(e + 2) == 0)
            return rd16(e + 4) == length + 2 ? page + at + 2 : NULL;
        at += rd16(e + 4);
    }
    return NULL;
}

static void *need(void *lib, const char *symbol)
{
    void *p = dlsym(lib, symbol);

    if (!p) {
        say("%s", dlerror());
        exit(1);
    }
    return p;
}

/*
 * The data model makes one of these per coding block, with the content an uncoded unit has:
 * u16 length and the bytes. This one, found first, notes the block and its value.
 */
typedef void (*cb_meta_fn)(void *, const void *, const void *, uint64_t, uint32_t, const uint8_t *, uint32_t);
void sim_cb_meta(void *self, const void *name, const void *version, uint64_t block, uint32_t size,
                 const uint8_t *content, uint32_t functions) __asm__(CB_META);
void sim_cb_meta(void *self, const void *name, const void *version, uint64_t block, uint32_t size,
                 const uint8_t *content, uint32_t functions)
{
    uint64_t b = block - BLOCK_FIRST;
    struct pointer (*value_of)(const void *self, int lock);

    ((cb_meta_fn)(uintptr_t)need(model, CB_META))(self, name, version, block, size, content, functions);
    if (b >= BLOCK_COUNT || !content)
        return;
    *(void **)&value_of = need(model, "_ZNK6NSyset12CSysetCbMeta10getVariantEi");
    blocks[b].value = value_of(self, 0).to;
    blocks[b].size = size;
    blocks[b].uncoded = content + 2;
}

/* Every coding block's value: the page's content as it is now, or the uncoded unit's. */
static void take_coding(void)
{
    static uint8_t page[PAGE_SIZE];
    int (*set)(void *value, unsigned access, unsigned state, const void *buffer);
    void (*buffer_make)(void *), (*buffer_end)(void *);
    unsigned (*buffer_fill)(void *, const void *, unsigned, unsigned);
    void *p = MAP_FAILED;
    int fd = shm_open(PAGE_NAME, O_RDONLY, 0);
    unsigned b;

    memset(page, 0, sizeof page);
    if (fd >= 0) {
        p = mmap(NULL, PAGE_SIZE, PROT_READ, MAP_SHARED, fd, 0);
        close(fd);
    }
    if (p == MAP_FAILED)
        say("no %s: the unit is not coded", PAGE_NAME);
    else {
        memcpy(page, p, sizeof page);
        munmap(p, PAGE_SIZE);
    }
    *(void **)&set = need(model, "_ZN6NSyset17CSysetVariantImpl9setBufferEhhRK9CHBBuffer");
    *(void **)&buffer_make = need(RTLD_DEFAULT, "_ZN9CHBBufferC1Ev");
    *(void **)&buffer_end = need(RTLD_DEFAULT, "_ZN9CHBBufferD1Ev");
    *(void **)&buffer_fill = need(RTLD_DEFAULT, "_ZN9CHBBuffer6copyToEPKvjj");
    for (b = 0; b < BLOCK_COUNT; b++) {
        uint32_t buffer[OBJECT] = { 0 };
        const uint8_t *bytes;
        if (!blocks[b].value)
            continue;
        bytes = coded(page, b, blocks[b].size);
        buffer_make(buffer);
        buffer_fill(buffer, bytes ? bytes : blocks[b].uncoded, blocks[b].size, 0);
        if (set(blocks[b].value, VALUE_WRITE, VALUE_SET, buffer) != 0)
            say("block 0x%x refuses its content", BLOCK_FIRST + b);
        buffer_end(buffer);
    }
}

static void *library(const char *name)
{
    void *lib = dlopen(name, RTLD_NOW | RTLD_GLOBAL);

    if (!lib) {
        say("%s", dlerror());
        exit(1);
    }
    return lib;
}

static void load_settings(void)
{
    void *(*make)(void);
    struct pointer (*tree)(const void *config);
    void *lib, *config;

    library("libsys_trace_clienttrace.so.4");   /* the next ones take their program to have linked these */
    library("libsys_colibry.so.4");
    model = library("libsys_data_systemsettings_datamodel.so");
    lib = library("libsys_data_prj_nbt_systemsettings_srvconf.so");
    *(void **)&make = need(lib, "getInstance");
    *(void **)&tree = need(lib, "_ZNK6NSyset22CSysetServerConfigImpl12getDataModelEv");
    if (!(config = make())) {
        say("the settings library makes no configuration");
        exit(1);
    }
    settings = tree(config);
}

/* An application's settings as the data model writes them, into out: their length. */
static unsigned settings_of(const char *name, uint8_t *out, unsigned room)
{
    uint32_t text[OBJECT] = { 0 }, stream[OBJECT] = { 0 }, buffer[OBJECT] = { 0 };
    void (*string_make)(void *, const char *), (*string_end)(void *);
    void (*stream_make)(void *), (*stream_end)(void *);
    void (*buffer_make)(void *, const void *), (*buffer_end)(void *);
    unsigned (*buffer_size)(const void *);
    void (*buffer_read)(const void *, void *, unsigned, unsigned);
    void (*dsi_write)(void *tree, const void *name, void *stream, unsigned with);
    unsigned n;

    *(void **)&string_make = need(RTLD_DEFAULT, "_ZN9CHBStringC1EPKc");
    *(void **)&string_end = need(RTLD_DEFAULT, "_ZN9CHBStringD1Ev");
    *(void **)&stream_make = need(RTLD_DEFAULT, "_ZN13CHBByteStreamC1Ev");
    *(void **)&stream_end = need(RTLD_DEFAULT, "_ZN13CHBByteStreamD1Ev");
    *(void **)&buffer_make = need(RTLD_DEFAULT, "_ZN9CHBBufferC1ERK13CHBByteStream");
    *(void **)&buffer_end = need(RTLD_DEFAULT, "_ZN9CHBBufferD1Ev");
    *(void **)&buffer_size = need(RTLD_DEFAULT, "_ZNK9CHBBuffer7getSizeEv");
    *(void **)&buffer_read = need(RTLD_DEFAULT, "_ZNK9CHBBuffer8copyFromEPvjj");
    *(void **)&dsi_write = need(model, "_Z8DSIWrite18THBRefCountPointerIN6NSyset18CSysetBaseMetaImplEERK9CHBStringR13CHBByteStreamh");
    take_coding();
    string_make(text, name);
    stream_make(stream);
    dsi_write(&settings, text, stream, 0xff);   /* every value, whatever its state */
    buffer_make(buffer, stream);
    n = buffer_size(buffer);
    if (n > room)
        n = 0;
    if (n)
        buffer_read(buffer, out, n, 0);
    buffer_end(buffer);
    stream_end(stream);
    string_end(text);
    return n;
}

static struct client *client_of(const uint32_t id[2])
{
    unsigned i;

    for (i = 0; i < MAX_CLIENTS; i++)
        if (clients[i].scoid && clients[i].id[0] == id[0] && clients[i].id[1] == id[1])
            return &clients[i];
    return NULL;
}

/* One answer, in as many messages as it takes: the first to the client's first channel. */
static void answer(const struct header *asked, struct client *c, uint32_t result, uint32_t id, uint32_t sequence,
                   const void *data, unsigned length)
{
    struct header h = *asked;
    struct event e = { 0, result, id, sequence };
    unsigned total = sizeof e + length, sent = 0;

    h.command = CMD_RESPONSE;
    while (sent < total) {
        unsigned part = total - sent > MAX_PACKET ? MAX_PACKET : total - sent;
        iov_t v[3];
        h.more = sent + part < total;
        h.length = part;
        SETIOV(&v[0], &h, sizeof h);
        if (!sent) {
            SETIOV(&v[1], &e, sizeof e);
            SETIOV(&v[2], (const uint8_t *)data, part - sizeof e);
        } else
            SETIOV(&v[1], (const uint8_t *)data + sent - sizeof e, part);
        if (MsgSendv(c->coid[sent > 0], v, sent ? 2 : 3, NULL, 0) == -1) {
            say("answering client %u: %s", c->id[0], strerror(errno));
            return;
        }
        sent += part;
    }
}

static void request(const struct header *h, const struct event *e, const uint8_t *data, unsigned length)
{
    static uint8_t out[0x10000];
    static uint32_t operation;
    struct client *c = client_of(h->client);
    uint32_t zero = 0;

    if (!c)
        return;
    if (e->type == REGISTER_NOTIFY && e->id == SETTINGS)
        c->settings_sequence = e->sequence;
    else if (e->type == REQUEST_NOTIFY && e->id == LAST_CHANGE)
        answer(h, c, RESULT_DATA_OK, e->id, e->sequence, &zero, sizeof zero);
    else if (e->type == REQUEST && e->id == LOGIN && length > 4 && memchr(data + 4, 0, length - 4)) {
        uint32_t head[2];
        unsigned n = settings_of((const char *)data + 4, out + sizeof head, sizeof out - sizeof head);
        head[0] = ++operation;
        head[1] = n;
        memcpy(out, head, sizeof head);
        say("%s: %u bytes of settings", (const char *)data + 4, n);
        answer(h, c, RESULT_OK, SETTINGS, c->settings_sequence, out, sizeof head + n);
    }
}

static void connect_client(int rcvid, const struct _msg_info *info, const struct header *h, const struct peer *p, int chid)
{
    struct peer self = { { (uint32_t)chid, (uint32_t)chid }, (uint32_t)getpid(), 0 };
    unsigned i;

    for (i = 0; i < MAX_CLIENTS && clients[i].scoid; i++)
        ;
    if (i == MAX_CLIENTS
        || (clients[i].coid[0] = ConnectAttach(info->nd, (pid_t)p->pid, (int)p->channel[0], _NTO_SIDE_CHANNEL, _NTO_COF_CLOEXEC)) == -1
        || (clients[i].coid[1] = ConnectAttach(info->nd, (pid_t)p->pid, (int)p->channel[1], _NTO_SIDE_CHANNEL, _NTO_COF_CLOEXEC)) == -1) {
        MsgError(rcvid, i == MAX_CLIENTS ? EAGAIN : errno);
        return;
    }
    clients[i].id[0] = h->client[0];
    clients[i].id[1] = h->client[1];
    clients[i].scoid = info->scoid;
    clients[i].settings_sequence = 0;
    MsgReply(rcvid, EOK, &self, sizeof self);
}

static void disconnected(int scoid)
{
    unsigned i;

    for (i = 0; i < MAX_CLIENTS; i++)
        if (clients[i].scoid == scoid) {
            ConnectDetach(clients[i].coid[0]);
            ConnectDetach(clients[i].coid[1]);
            clients[i].scoid = 0;
        }
    ConnectDetach(scoid);
}

int main(void)
{
    int (*sb_open)(const char *), (*sb_register)(int, const char *, int, int, int, void *);
    union { struct _pulse pulse; struct { struct header h; uint8_t rest[4096]; } m; uint16_t type; } in;
    uint32_t id[2];
    void *lib;
    int chid, broker;

    load_settings();
    lib = library("libsys_dsi_servicebroker.so.2");
    *(void **)&sb_open = need(lib, "SBOpen");
    *(void **)&sb_register = need(lib, "SBRegisterInterface");
    if ((chid = ChannelCreate(_NTO_CHF_DISCONNECT)) == -1 || (broker = sb_open(BROKER)) == -1
        || sb_register(broker, SERVICE, 1, 2, chid, id) != 0) {
        say("%s: %s", BROKER, strerror(errno));
        return 1;
    }
    say("%s is up", SERVICE);
    for (;;) {
        struct _msg_info info;
        int rcvid = MsgReceive(chid, &in, sizeof in, &info);
        unsigned length;

        if (rcvid == 0) {
            if (in.pulse.code == _PULSE_CODE_DISCONNECT)
                disconnected(in.pulse.scoid);
            continue;
        }
        if (rcvid == -1)
            continue;
        if (info.msglen < (int)(sizeof in.m.h + sizeof(struct event))) {
            MsgError(rcvid, in.type == _IO_CONNECT ? ENOSYS : EINVAL);
            continue;
        }
        length = info.msglen - sizeof in.m.h;
        if (in.m.h.command == CMD_CONNECT) {
            connect_client(rcvid, &info, &in.m.h, (const struct peer *)in.m.rest, chid);
            continue;
        }
        MsgReply(rcvid, EOK, NULL, 0);
        if (in.m.h.command == CMD_REQUEST)
            request(&in.m.h, (const struct event *)in.m.rest, in.m.rest + sizeof(struct event), length - sizeof(struct event));
    }
}
