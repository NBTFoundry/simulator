/* SPDX-License-Identifier: MPL-2.0 */
/*
 * sim-coding: the car's coding for iDrive, as the shared memory object /sysetpage.
 *
 * On the unit a system process fills the page from the coding the car was given.
 * iDrive reads its 17 coding blocks from it at start; without the page every block
 * is empty and iDrive has no main menu. This program writes the page.
 *
 * Nothing of the coding is in this file: the name of each coding function, its
 * block, byte and mask, and the content of each block for a car with nothing
 * chosen, are read from the unit's own library (libhmicoding.so) when the program
 * runs. The simulator only chooses values by name (coding.conf).
 *
 * The page: byte 0 = 1; u16 length of the table; the table, {u32 key, u16 length}
 * per item; the items in the table's order. A coding block is a u16 data version
 * and the block's bytes. No checksum. Readers take 8192 bytes.
 *
 *   sim-coding make [NAME=VALUE...]   write the page: the library's content, coding.conf, the arguments
 *   sim-coding set NAME=VALUE...      change the page that exists (iDrive reads it at its start)
 *   sim-coding show [TEXT]            the page's values, functions whose name holds TEXT
 *   sim-coding list [TEXT]            the functions: block, byte, mask
 *   sim-coding values NAME            the values a function names
 * Options, before the command: -l library, -c configuration file.
 *
 * NBT (built with SIM_NBT): iDrive asks the settings service for its coding. The 8 blocks'
 * content for a car with nothing chosen is in that service's configuration library, the
 * functions are in iDrive itself (HmiMain3D). The page is ours there: the simulator's
 * settings service (guest/nbt/sim_syset.c) hands out what it holds.
 */
#include <ctype.h>
#ifdef SIM_NBT
#include <dlfcn.h>
#endif
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#define PAGE_NAME "/sysetpage"
#define PAGE_SIZE 0x2000
#define DEFAULT_CONF "/proc/boot/coding.conf"

#define BLOCK_FIRST 0x3000
#define FEATURE_SIZE 0x24

#ifdef SIM_NBT
#define DEFAULT_LIB "/opt/hmi/bin/HmiMain3D"
#define SYSET_LIB "libsys_data_prj_nbt_systemsettings_srvconf.so"
#define BLOCK_COUNT 8
#define BLOCK_CAF_ID 0x3006
/* Block 0x3000 + i is the page's item with this key. */
static const uint8_t block_key[BLOCK_COUNT] = { 1, 2, 3, 4, 5, 6, 7, 8 };
static const char *const block_name[BLOCK_COUNT] = {
    "HMI", "ExBox", "Audio_System", "Telefon_Telematik_Online", "System_Adjustment", "FES", "CAF_ID", "SIGNATURE",
};
static const struct { uint32_t key; uint16_t len; } raw_items[] = { { 0, 0 } };
#define RAW_COUNT 0u
#else
#define DEFAULT_LIB "/opt/hmi/lib/libhmicoding.so"
#define BLOCK_COUNT 17
#define BLOCK_CAF_ID 0x300f

/* Block 0x3000 + i is the page's item with this key. */
static const uint8_t block_key[BLOCK_COUNT] = { 7, 5, 1, 13, 12, 3, 9, 8, 6, 4, 10, 15, 16, 17, 14, 2, 11 };
static const char *const block_name[BLOCK_COUNT] = {
    "HMI", "ExBox", "Audio_System", "Telefon_Telematik_Online", "System_Adjustment", "DISPLAY_PIP_CONFIG",
    "NAVIGATION", "LANGUAGE", "FES", "EFFICIENT_DYNAMICS", "SARAH", "TOUCH_COMMAND", "HUD", "KOMBI", "TL_ID",
    "CAF_ID", "SIGNATURE",
};
/* Raw items iDrive asks for besides the blocks: the service phone numbers. */
static const struct { uint32_t key; uint16_t len; } raw_items[] = {
    { 0xf0004001, 51 }, { 0xf0004002, 51 }, { 0xf0004003, 51 }, { 0xf0004004, 51 }, { 0xf0004005, 36 },
};
#define RAW_COUNT (sizeof raw_items / sizeof raw_items[0])
#endif

struct feature {            /* one named value of a coding function */
    const char *name;       /* the function */
    const char *value_name; /* va_<function>_<value> */
    uint16_t block, first, last;
    uint8_t mask, value;
};

static uint8_t *lib;        /* the library's file */
static size_t lib_size;
static struct feature *features;
static unsigned feature_count;
static char caf_name[96];
static uint8_t block_default[BLOCK_COUNT][256];
static uint16_t block_size[BLOCK_COUNT];
static uint16_t data_version = 0x0613;

static void die(const char *fmt, const char *arg)
{
    fprintf(stderr, "sim-coding: ");
    fprintf(stderr, fmt, arg);
    fprintf(stderr, "\n");
    exit(1);
}

static uint16_t rd16(const uint8_t *p) { return (uint16_t)(p[0] | p[1] << 8); }
static uint32_t rd32(const uint8_t *p) { return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24; }
static void wr16(uint8_t *p, unsigned v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void wr32(uint8_t *p, uint32_t v) { wr16(p, v & 0xffff); wr16(p + 2, v >> 16); }

/* ---- the library ---- */

/* Address in the loaded library -> place in its file (program headers). */
static const uint8_t *at(uint32_t address, size_t need)
{
    unsigned phoff = rd32(lib + 28), phentsize = rd16(lib + 42), phnum = rd16(lib + 44), i;

    for (i = 0; i < phnum; i++) {
        const uint8_t *ph = lib + phoff + i * phentsize;
        uint32_t offset = rd32(ph + 4), vaddr = rd32(ph + 8), filesz = rd32(ph + 16);

        if (rd32(ph) == 1 && address >= vaddr && address - vaddr + need <= filesz
            && offset + (address - vaddr) + need <= lib_size)
            return lib + offset + (address - vaddr);
    }
    return NULL;
}

static uint32_t address_of(size_t file_offset)
{
    unsigned phoff = rd32(lib + 28), phentsize = rd16(lib + 42), phnum = rd16(lib + 44), i;

    for (i = 0; i < phnum; i++) {
        const uint8_t *ph = lib + phoff + i * phentsize;
        uint32_t offset = rd32(ph + 4), vaddr = rd32(ph + 8), filesz = rd32(ph + 16);

        if (rd32(ph) == 1 && file_offset >= offset && file_offset - offset < filesz)
            return vaddr + (uint32_t)(file_offset - offset);
    }
    return 0;
}

static const char *string_at(uint32_t address)
{
    const uint8_t *p = address ? at(address, 1) : NULL;

    if (!p || !memchr(p, 0, lib_size - (size_t)(p - lib)))
        return "";
    return (const char *)p;
}

static void load_library(const char *path)
{
    struct stat st;
    int fd = open(path, O_RDONLY);
    size_t got = 0;

    if (fd < 0 || fstat(fd, &st) != 0)
        die("%s: no such library (an image made from a whole /opt holds it)", path);
    lib_size = (size_t)st.st_size;
    lib = malloc(lib_size + 1);
    while (lib && got < lib_size) {
        ssize_t n = read(fd, lib + got, lib_size - got);
        if (n <= 0)
            break;
        got += (size_t)n;
    }
    close(fd);
    if (!lib || got != lib_size || lib_size < 52 || memcmp(lib, "\177ELF\1\1", 6) != 0)
        die("%s: not a 32-bit little-endian ELF file", path);
    lib[lib_size] = 0;
}

/*
 * The table of coding functions: records of 0x24 bytes, from the one whose value is
 * named va_FIRST_ENTRY to va_LAST_ENTRY. The library holds it more than once; the copy
 * with a block in every record is the one to read.
 */
static unsigned read_features_at(size_t start, struct feature *out, char *caf, size_t caf_size)
{
    unsigned n = 0, with_block = 0;
    size_t o;

    for (o = start; o + FEATURE_SIZE <= lib_size; o += FEATURE_SIZE, n++) {
        const uint8_t *r = lib + o;
        const char *value_name = string_at(rd32(r + 0x18));

        if (n == 0) {
            if (caf)
                snprintf(caf, caf_size, "%s", string_at(rd32(r)));
        } else if (strcmp(value_name, "va_LAST_ENTRY") == 0) {
            return out ? n : with_block;
        } else if (strncmp(value_name, "va_", 3) != 0) {
            return 0;
        }
        if (rd16(r + 8) >= BLOCK_FIRST && rd16(r + 8) < BLOCK_FIRST + BLOCK_COUNT)
            with_block++;
        if (out) {
            out[n].name = string_at(rd32(r + 4));
            out[n].value_name = value_name;
            out[n].block = rd16(r + 8);
            out[n].first = (uint16_t)(rd16(r + 0x0a) + rd16(r + 0x0e));
            out[n].last = (uint16_t)(rd16(r + 0x0c) + rd16(r + 0x0e));
            out[n].mask = r[0x10];
            out[n].value = r[0x11];
        }
    }
    return 0;
}

static void find_features(void)
{
    static const char first[] = "va_FIRST_ENTRY";
    size_t s, o, best = 0;
    unsigned best_score = 0;

    for (s = 0; s + sizeof first <= lib_size; s++) {
        uint32_t address;

        if (memcmp(lib + s, first, sizeof first) != 0 || !(address = address_of(s)))
            continue;
        for (o = 0x18; o + 4 <= lib_size; o += 4) {
            unsigned score;

            if (rd32(lib + o) != address)
                continue;
            score = read_features_at(o - 0x18, NULL, NULL, 0);
            if (score > best_score) {
                best_score = score;
                best = o - 0x18;
            }
        }
    }
    if (!best_score)
        die("%s", "the library holds no table of coding functions");
    feature_count = (unsigned)((lib_size - best) / FEATURE_SIZE);
    features = calloc(feature_count, sizeof *features);
    if (!features)
        die("%s", "out of memory");
    feature_count = read_features_at(best, features, caf_name, sizeof caf_name);
}

#ifdef SIM_NBT
/*
 * The content of each block for a car with nothing chosen: the settings service's
 * configuration library makes one object per block, NSyset::CSysetCbMeta(name, version,
 * block, size, content, functions), the content being its own length (u16) and the bytes.
 * The constructor is the one below, so making the configuration tells the contents.
 */
#define CB_META "_ZN6NSyset12CSysetCbMetaC1ERK9CHBStringRKNS_17CSysetVersionInfoEyjPKhj"
typedef void (*cb_meta_fn)(void *, const void *, const void *, uint64_t, uint32_t, const uint8_t *, uint32_t);
static void *syset, *syset_model;

void sim_cb_meta(void *self, const void *name, const void *version, uint64_t block, uint32_t size,
                 const uint8_t *content, uint32_t functions) __asm__(CB_META);
void sim_cb_meta(void *self, const void *name, const void *version, uint64_t block, uint32_t size,
                 const uint8_t *content, uint32_t functions)
{
    static cb_meta_fn next;
    uint64_t b = block - BLOCK_FIRST;

    if (!next && !(next = (cb_meta_fn)(uintptr_t)dlsym(syset_model, CB_META)))
        die("%s", "the settings service's data model lacks a constructor");
    if (b < BLOCK_COUNT && content && size && size <= sizeof block_default[0]) {
        block_size[b] = (uint16_t)size;
        memcpy(block_default[b], content + 2, size);
    }
    next(self, name, version, block, size, content, functions);
}

static void find_defaults(void)
{
    /* It takes for granted that its program links the first three. */
    static const char *const libs[] = { "libsys_trace_clienttrace.so.4", "libsys_colibry.so.4",
        "libsys_data_systemsettings_datamodel.so", SYSET_LIB };
    void *(*make)(void);
    unsigned b;

    for (b = 0; b < sizeof libs / sizeof libs[0]; b++) {
        syset_model = syset;
        if (!(syset = dlopen(libs[b], RTLD_NOW | RTLD_GLOBAL)))
            die("%s", dlerror());
    }
    make = (void *(*)(void))(uintptr_t)dlsym(syset, "getInstance");
    if (!make || !make())
        die("%s: makes no configuration", SYSET_LIB);
    for (b = 0; b < BLOCK_COUNT; b++)
        if (!block_size[b])
            die("%s", "the settings service's library lacks a coding block");
}
#else
/*
 * The content of each block for a car with nothing chosen: the library's table of
 * {u32 key, u16 length, u16 size, pointer}, sorted by key; the blocks are keys 1 to 17.
 * A block whose content is not in the file is all zero.
 */
static void find_defaults(void)
{
    size_t o;

    for (o = 0; o + 12 * BLOCK_COUNT <= lib_size; o += 4) {
        unsigned k;

        for (k = 0; k < BLOCK_COUNT; k++) {
            const uint8_t *r = lib + o + 12 * k;
            unsigned size = rd16(r + 6);

            if (rd32(r) != k + 1 || rd16(r + 4) != size || size == 0 || size > sizeof block_default[0])
                break;
        }
        if (k < BLOCK_COUNT)
            continue;
        for (k = 0; k < BLOCK_COUNT; k++) {
            unsigned b;
            const uint8_t *r, *content;

            for (b = 0; block_key[b] != k + 1; b++)
                ;
            r = lib + o + 12 * k;
            block_size[b] = rd16(r + 6);
            content = at(rd32(r + 8), block_size[b]);   /* none in the file: all zero */
            if (content)
                memcpy(block_default[b], content, block_size[b]);
        }
        return;
    }
    die("%s", "the library holds no table of block contents");
}
#endif

/* ---- functions and values ---- */

static const struct feature *function_named(const char *name)
{
    unsigned i;

    for (i = 1; i < feature_count; i++)
        if (strcasecmp(features[i].name, name) == 0 && features[i].block >= BLOCK_FIRST
            && features[i].block < BLOCK_FIRST + BLOCK_COUNT)
            return &features[i];
    return NULL;
}

/* What a value is called: the value name without "va_<function>_"; "aktiv" when nothing is left. */
static const char *short_value_name(const struct feature *f)
{
    size_t n = strlen(f->name);
    const char *v = f->value_name;

    if (strncmp(v, "va_", 3) == 0 && strncmp(v + 3, f->name, n) == 0) {
        v += 3 + n;
        while (*v == '_')
            v++;
        return *v ? v : "aktiv";
    }
    return v;
}

static int is_placeholder(const struct feature *f)
{
    return strcmp(short_value_name(f), "VariantVal") == 0;
}

static unsigned shift_of(uint8_t mask)
{
    unsigned s = 0;

    while (mask && !(mask & 1)) {
        mask >>= 1;
        s++;
    }
    return s;
}

static uint32_t field_get(const uint8_t *block, const struct feature *f)
{
    uint32_t v = 0;
    unsigned i;

    if (f->last > f->first) {       /* more than one byte: big-endian */
        for (i = f->first; i <= f->last; i++)
            v = v << 8 | block[i];
        return v;
    }
    return (uint32_t)(block[f->first] & f->mask) >> shift_of(f->mask);
}

static int field_set(uint8_t *block, const struct feature *f, uint32_t v)
{
    unsigned i;

    if (f->last > f->first) {
        for (i = f->last + 1; i-- > f->first; v >>= 8)
            block[i] = (uint8_t)v;
        return v == 0;
    }
    if ((v << shift_of(f->mask)) & ~(uint32_t)f->mask)
        return 0;
    block[f->first] = (uint8_t)((block[f->first] & ~f->mask) | (v << shift_of(f->mask)));
    return 1;
}

/* A value by its name, or as a number. */
static int value_of(const struct feature *f, const char *text, uint32_t *value)
{
    const struct feature *g;
    char *end;

    for (g = f; g < features + feature_count && strcmp(g->name, f->name) == 0; g++)
        if (!is_placeholder(g) && (strcasecmp(short_value_name(g), text) == 0 || strcasecmp(g->value_name, text) == 0)) {
            *value = g->value;
            return 1;
        }
    *value = (uint32_t)strtoul(text, &end, 0);
    return *text && !*end;
}

static const char *name_of_value(const struct feature *f, uint32_t value)
{
    const struct feature *g;

    for (g = f; g < features + feature_count && strcmp(g->name, f->name) == 0; g++)
        if (!is_placeholder(g) && g->value == value && g->last == g->first)
            return short_value_name(g);
    return "";
}

/* ---- the blocks and the page ---- */

static uint8_t blocks[BLOCK_COUNT][256];

static void apply(const char *assignment, const char *where)
{
    char name[96];
    const char *eq = strchr(assignment, '='), *v;
    const struct feature *f;
    uint32_t value;
    size_t n;

    if (!eq)
        die("%s: NAME=VALUE expected", assignment);
    n = (size_t)(eq - assignment);
    while (n && isspace((unsigned char)assignment[n - 1]))
        n--;
    if (n >= sizeof name)
        n = sizeof name - 1;
    memcpy(name, assignment, n);
    name[n] = 0;
    for (v = eq + 1; isspace((unsigned char)*v); v++)
        ;
    f = function_named(name);
    if (!f) {
        fprintf(stderr, "sim-coding: %s: no coding function named %s (sim-coding list)\n", where, name);
        exit(1);
    }
    if (!value_of(f, v, &value) || !field_set(blocks[f->block - BLOCK_FIRST], f, value)) {
        fprintf(stderr, "sim-coding: %s: %s takes no value %s (sim-coding values %s)\n", where, name, v, name);
        exit(1);
    }
}

static void apply_file(const char *path, int must_exist)
{
    char line[256];
    FILE *fp = fopen(path, "r");

    if (!fp) {
        if (must_exist)
            die("%s: cannot be read", path);
        return;
    }
    while (fgets(line, sizeof line, fp)) {
        char *p = line, *end;

        if ((end = strchr(p, '#')))
            *end = 0;
        while (isspace((unsigned char)*p))
            p++;
        for (end = p + strlen(p); end > p && isspace((unsigned char)end[-1]); end--)
            ;
        *end = 0;
        if (*p)
            apply(p, path);
    }
    fclose(fp);
}

/*
 * The CAF_ID block names the coding description the car was coded with; iDrive
 * compares it with the one its table was made from (HU_NBT_EVO_<8 hex>_<a>_<b>_<c>.xml):
 * bytes 1..4 the number, 5..7 the three versions.
 */
static void set_caf_id(void)
{
    unsigned number, a, b, c;
    const char *p = strrchr(caf_name, '/');
    uint8_t *block = blocks[BLOCK_CAF_ID - BLOCK_FIRST];

    p = p ? p + 1 : caf_name;
    while (*p && !(isxdigit((unsigned char)p[0]) && strspn(p, "0123456789abcdefABCDEF") == 8))
        p++;
    if (sscanf(p, "%8x_%u_%u_%u", &number, &a, &b, &c) != 4 || block_size[BLOCK_CAF_ID - BLOCK_FIRST] < 8)
        return;
    block[1] = (uint8_t)(number >> 24);
    block[2] = (uint8_t)(number >> 16);
    block[3] = (uint8_t)(number >> 8);
    block[4] = (uint8_t)number;
    block[5] = (uint8_t)a;
    block[6] = (uint8_t)b;
    block[7] = (uint8_t)c;
}

static uint8_t *map_page(int create)
{
    int fd = shm_open(PAGE_NAME, create ? O_RDWR | O_CREAT : O_RDWR, 0666);
    uint8_t *page;

    if (fd < 0)
        die("%s: no such page (sim-coding make)", PAGE_NAME);
    if (create && ftruncate(fd, PAGE_SIZE) != 0)
        die("%s: cannot be sized", PAGE_NAME);
    page = mmap(NULL, PAGE_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (page == MAP_FAILED)
        die("%s: cannot be mapped", PAGE_NAME);
    return page;
}

/* An item of the page by its key; NULL when the page has none. */
static uint8_t *page_item(uint8_t *page, uint32_t key, unsigned *len)
{
    unsigned table = rd16(page + 1), i, offset = 3 + table;

    if (page[0] != 1 || table % 6 || 3 + table > PAGE_SIZE)
        return NULL;
    for (i = 0; i < table / 6; i++) {
        const uint8_t *e = page + 3 + i * 6;

        if (offset + rd16(e + 4) > PAGE_SIZE)
            return NULL;
        if (rd32(e) == key) {
            *len = rd16(e + 4);
            return page + offset;
        }
        offset += rd16(e + 4);
    }
    return NULL;
}

static void write_page(void)
{
    static uint8_t image[PAGE_SIZE];
    const unsigned raw = RAW_COUNT;
    unsigned items = BLOCK_COUNT + raw, k, i, e = 3, o = 3 + items * 6;

    image[0] = 1;
    wr16(image + 1, items * 6);
    for (k = 1; k <= BLOCK_COUNT; k++) {            /* the blocks, by key */
        unsigned b;

        for (b = 0; block_key[b] != k; b++)
            ;
        wr32(image + e, k);
        wr16(image + e + 4, block_size[b] + 2u);
        e += 6;
        wr16(image + o, data_version);
        memcpy(image + o + 2, blocks[b], block_size[b]);
        o += block_size[b] + 2u;
    }
    for (i = 0; i < raw; i++) {
        wr32(image + e, raw_items[i].key);
        wr16(image + e + 4, raw_items[i].len);
        e += 6;
        o += raw_items[i].len;
    }
    memcpy(map_page(1), image, sizeof image);
}

/* The blocks of the page that exists; a block it lacks keeps the library's content. */
static uint8_t *read_page(void)
{
    uint8_t *page = map_page(0);
    unsigned b, len;

    for (b = 0; b < BLOCK_COUNT; b++) {
        uint8_t *item = page_item(page, block_key[b], &len);

        memcpy(blocks[b], block_default[b], block_size[b]);
        if (item && len == block_size[b] + 2u) {
            memcpy(blocks[b], item + 2, block_size[b]);
            if (b == 0)
                data_version = rd16(item);
        }
    }
    return page;
}

/* ---- commands ---- */

static int holds(const char *name, const char *text)
{
    size_t n = text ? strlen(text) : 0;

    if (!n)
        return 1;
    for (; *name; name++)
        if (strncasecmp(name, text, n) == 0)
            return 1;
    return 0;
}

static void show(const char *text, int with_values)
{
    unsigned i;

    for (i = 1; i < feature_count; i++) {
        const struct feature *f = &features[i];
        unsigned b = (unsigned)(f->block - BLOCK_FIRST);

        if (b >= BLOCK_COUNT || strcmp(f->name, features[i - 1].name) == 0 || !holds(f->name, text))
            continue;
        if (with_values) {
            uint32_t v = field_get(blocks[b], f);
            printf("%s = %lu %s\n", f->name, (unsigned long)v, name_of_value(f, v));
        } else {
            printf("%-44s %-24s byte %3u", f->name, block_name[b], (unsigned)f->first);
            if (f->last > f->first)
                printf("..%u\n", (unsigned)f->last);
            else
                printf(" mask 0x%02x\n", (unsigned)f->mask);
        }
    }
}

int main(int argc, char **argv)
{
    const char *library = DEFAULT_LIB, *conf = DEFAULT_CONF, *command;
    int c, i, conf_given = 0;

    while ((c = getopt(argc, argv, "l:c:")) != -1) {
        if (c == 'l') {
            library = optarg;
        } else if (c == 'c') {
            conf = optarg;
            conf_given = 1;
        } else {
            fprintf(stderr, "usage: sim-coding [-l library] [-c file] make|set|show|list|values ...\n");
            return 2;
        }
    }
    command = optind < argc ? argv[optind++] : "";
    load_library(library);
    find_features();
    find_defaults();

    if (strcmp(command, "make") == 0) {
        unsigned b;

        for (b = 0; b < BLOCK_COUNT; b++)
            memcpy(blocks[b], block_default[b], block_size[b]);
        set_caf_id();
        apply_file(conf, conf_given);
        for (i = optind; i < argc; i++)
            apply(argv[i], "argument");
        write_page();
        printf("sim-coding: %s written: %u named values of %s\n", PAGE_NAME, feature_count, caf_name);
    } else if (strcmp(command, "set") == 0 && optind < argc) {
        read_page();
        for (i = optind; i < argc; i++)
            apply(argv[i], "argument");
        write_page();
    } else if (strcmp(command, "show") == 0) {
        read_page();
        show(optind < argc ? argv[optind] : NULL, 1);
    } else if (strcmp(command, "list") == 0) {
        show(optind < argc ? argv[optind] : NULL, 0);
    } else if (strcmp(command, "values") == 0 && optind < argc) {
        const struct feature *f = function_named(argv[optind]), *g;

        if (!f)
            die("no coding function named %s", argv[optind]);
        for (g = f; g < features + feature_count && strcmp(g->name, f->name) == 0; g++)
            if (!is_placeholder(g))
                printf("%s = %u %s\n", f->name, (unsigned)g->value, short_value_name(g));
    } else {
        fprintf(stderr, "usage: sim-coding [-l library] [-c file] make [NAME=VALUE...] | set NAME=VALUE... |"
                        " show [TEXT] | list [TEXT] | values NAME\n");
        return 2;
    }
    return 0;
}
