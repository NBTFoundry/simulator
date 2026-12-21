/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Binary shaders (included by libglesv2.c after the generated exports).
 *
 * The unit's HMI holds its shaders only as binaries for its own GPU (PowerVR SGX,
 * glShaderBinary with format 0x8C0A) and no source. The host cannot run those. A binary
 * carries its interface though: the names, types and precisions of its attributes,
 * uniforms and varyings. So glShaderBinary keeps that interface, and glLinkProgram,
 * when both stages of a program are known, gives the host GLSL for them:
 *
 *   1. a replacement written for that very binary, if one exists:
 *      $NBT_SIM_SHADER_DIR (default /tmp/shaders), then /proc/boot/hmi/shaders,
 *      file <hash>.glsl, <hash> = 16 hex digits, FNV-1a 64 of the binary;
 *   2. else a shader made from the interface alone: position through the matrices it
 *      names, texture by its first sampler and coordinate, colour by what it calls colour
 *      (the unit's materials: CO uniforms, base_co/mixed_co/cm/mc from the vertex stage);
 *      a shape with neither a picture nor a colour known is not drawn.
 *
 * Nothing of the binary's machine code is read. /tmp/sim-shaders.log lists every program
 * (hashes, where each source came from, compile and link results); with
 * NBT_SIM_SHADER_DUMP=1 the generated sources are written next to it
 * (/tmp/shaders-gen/<hash>.glsl), ready to be edited into replacements.
 */
#include <ctype.h>
#include <stdarg.h>
#include <sys/stat.h>

#define SB_FORMAT_SGX 0x8C0Au
#define SB_MAGIC 0x38B4FA10u
#define SB_MAX_SYMS 96
#define SB_NAME 64

enum { SB_FLOAT = 2, SB_VEC2, SB_VEC3, SB_VEC4, SB_INT, SB_MAT3 = 0x12, SB_MAT4 = 0x16,
       SB_SAMPLER2D = 0x18, SB_SAMPLERCUBE = 0x1A, SB_SAMPLEREXT = 0x1E };
enum { SB_UNIFORM = 3, SB_ATTRIBUTE = 4, SB_VERT_OUT = 5, SB_FRAG_IN = 6, SB_FRAG_OUT = 7 };

struct sb_sym {
    char     name[SB_NAME];
    uint16_t builtin;
    uint8_t  type, qualifier, precision;
    uint16_t array;                    /* declared size, 0: not an array */
};

struct sb_shader {
    struct sb_shader *next;
    GLuint   id;
    int      fragment;
    int      deleted;                  /* glDeleteShader while attached */
    uint64_t hash;
    int      nsyms;
    struct sb_sym syms[SB_MAX_SYMS];
};

struct sb_attach {
    struct sb_attach *next;
    GLuint program, shader;
};

static struct sb_shader *g_sb_shaders;
static struct sb_attach *g_sb_attached;

static void sb_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void sb_log(const char *fmt, ...)
{
    static int lines;
    char line[512];
    va_list ap;
    int fd, n;
    if (lines > 20000) {
        return;
    }
    lines++;
    va_start(ap, fmt);
    n = vsnprintf(line, sizeof(line) - 1, fmt, ap);
    va_end(ap);
    if (n < 0) {
        return;
    }
    if (n > (int)sizeof(line) - 2) {
        n = (int)sizeof(line) - 2;
    }
    line[n++] = '\n';
    fd = open("/tmp/sim-shaders.log", O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd >= 0) {
        (void)write(fd, line, (size_t)n);
        close(fd);
    }
}

/* ---- the binary's interface ---- */

static uint32_t sb_be32(const uint8_t *p) { return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
static uint16_t sb_be16(const uint8_t *p) { return (uint16_t)(p[0] << 8 | p[1]); }

/*
 * Layout (all big-endian): 0x00 magic, 0x1C length of what follows the 0x20-byte header,
 * 0x20 stage (0 vertex, 1 fragment), code blocks from 0x44 (u32 length, then " PSU"...),
 * u16 count + floats, u16 count + symbols. A symbol: name, NUL, u16 built-in id, u8 type,
 * u8 qualifier, u8 precision, u8 flags, u16 active size, u16 declared size, u8 register
 * type, u16 base, u8 components, u16 mask, u16 members.
 */
static int sb_parse(const uint8_t *d, size_t n, struct sb_shader *sh)
{
    size_t p = 0x44, i;
    unsigned count;
    if (n < 0x48 || sb_be32(d) != SB_MAGIC || sb_be32(d + 0x1C) != n - 0x20 || sb_be32(d + 0x20) > 1) {
        return 0;
    }
    sh->fragment = sb_be32(d + 0x20) == 1;
    while (p + 8 <= n && memcmp(d + p + 4, " PSU", 4) == 0) {
        uint32_t len = sb_be32(d + p);
        if (len < 12 || len > n - p - 4) {
            return 0;
        }
        p += 4 + len;
    }
    if (p + 2 > n) {
        return 0;
    }
    count = sb_be16(d + p);
    p += 2 + 4u * count;
    if (p + 2 > n) {
        return 0;
    }
    count = sb_be16(d + p);
    p += 2;
    sh->nsyms = 0;
    for (i = 0; i < count; i++) {
        const uint8_t *nul = p < n ? memchr(d + p, 0, n - p) : NULL;
        size_t len;
        if (!nul || (size_t)(nul - d) + 1 + 18 > n) {
            return 0;
        }
        len = (size_t)(nul - (d + p));
        if (sb_be16(nul + 1 + 16) != 0) {
            return 0;                  /* members: never seen, layout not known */
        }
        if (sh->nsyms < SB_MAX_SYMS && len < SB_NAME) {
            struct sb_sym *s = &sh->syms[sh->nsyms++];
            memcpy(s->name, d + p, len + 1);
            s->builtin = sb_be16(nul + 1);
            s->type = nul[3];
            s->qualifier = nul[4];
            s->precision = nul[5];
            s->array = sb_be16(nul + 9);
        }
        p = (size_t)(nul - d) + 1 + 18;
    }
    return p == n;
}

static uint64_t sb_fnv(const uint8_t *d, size_t n)
{
    uint64_t h = 0xcbf29ce484222325ull;
    while (n--) {
        h = (h ^ *d++) * 0x100000001b3ull;
    }
    return h;
}

static struct sb_shader *sb_find(GLuint id)
{
    struct sb_shader *s;
    for (s = g_sb_shaders; s && s->id != id; s = s->next) {
    }
    return s;
}

static void sb_drop(GLuint id)
{
    struct sb_shader **pp = &g_sb_shaders;
    while (*pp) {
        if ((*pp)->id == id) {
            struct sb_shader *s = *pp;
            *pp = s->next;
            free(s);
            return;
        }
        pp = &(*pp)->next;
    }
}

static int sb_is_attached(GLuint shader)
{
    struct sb_attach *a;
    for (a = g_sb_attached; a && a->shader != shader; a = a->next) {
    }
    return a != NULL;
}

/* ---- GLSL from an interface ---- */

struct sb_text { char *s; size_t n, cap; };

static void sb_add(struct sb_text *t, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void sb_add(struct sb_text *t, const char *fmt, ...)
{
    va_list ap;
    int n;
    if (t->cap - t->n < 512) {
        char *s = realloc(t->s, t->cap + 4096);
        if (!s) {
            return;
        }
        t->s = s;
        t->cap += 4096;
    }
    va_start(ap, fmt);
    n = vsnprintf(t->s + t->n, t->cap - t->n, fmt, ap);
    va_end(ap);
    if (n > 0 && (size_t)n < t->cap - t->n) {
        t->n += (size_t)n;
    }
}

static const char *sb_type(unsigned type)
{
    switch (type) {
    case SB_FLOAT: return "float";
    case SB_VEC2: return "vec2";
    case SB_VEC3: return "vec3";
    case SB_VEC4: return "vec4";
    case SB_INT: return "int";
    case SB_MAT3: return "mat3";
    case SB_MAT4: return "mat4";
    case SB_SAMPLER2D: return "sampler2D";
    case SB_SAMPLEREXT: return "sampler2D";   /* another process's texture: a plain one here */
    case SB_SAMPLERCUBE: return "samplerCube";
    default: return NULL;
    }
}

static const char *sb_precision(const struct sb_sym *s)
{
    return s->precision == 1 ? "lowp " : s->precision == 2 ? "mediump " : s->precision == 3 ? "highp " : "";
}

static int sb_has(const struct sb_sym *s, const char *word)
{
    char low[SB_NAME];
    size_t i;
    for (i = 0; s->name[i]; i++) {
        low[i] = (char)tolower((unsigned char)s->name[i]);
    }
    low[i] = 0;
    return strstr(low, word) != NULL;
}

/* The first symbol of a kind and type whose name holds `word` (NULL: any name). */
static const struct sb_sym *sb_pick(const struct sb_shader *sh, unsigned qualifier, unsigned type, const char *word)
{
    int i;
    for (i = 0; sh && i < sh->nsyms; i++) {
        const struct sb_sym *s = &sh->syms[i];
        if (s->builtin || s->qualifier != qualifier || s->type != type || s->array) {
            continue;
        }
        if (!word || sb_has(s, word)) {
            return s;
        }
    }
    return NULL;
}

/* A name without what marks it as attribute, varying or uniform: a_TexCoord, vTexCoord. */
static const char *sb_stem(const struct sb_sym *s)
{
    const char *n = s->name;
    if ((n[0] == 'a' || n[0] == 'v' || n[0] == 'u' || n[0] == 'f') && n[1] == '_') {
        return n + 2;
    }
    if ((n[0] == 'a' || n[0] == 'v' || n[0] == 'u' || n[0] == 'f') && isupper((unsigned char)n[1])) {
        return n + 1;
    }
    return n;
}

static int sb_same_stem(const struct sb_sym *a, const struct sb_sym *b)
{
    const char *x = sb_stem(a), *y = sb_stem(b);
    size_t i;
    for (i = 0; x[i] && y[i]; i++) {
        if (tolower((unsigned char)x[i]) != tolower((unsigned char)y[i])) {
            return 0;
        }
    }
    return i >= 3;                     /* one may go on: TexCoord, TextureCoordinate do not, Color0 does */
}

static void sb_declare(struct sb_text *t, const struct sb_shader *sh, unsigned qualifier, const char *keyword)
{
    int i;
    for (i = 0; i < sh->nsyms; i++) {
        const struct sb_sym *s = &sh->syms[i];
        const char *type = sb_type(s->type);
        if (s->builtin || s->qualifier != qualifier || !type || !strncmp(s->name, "gl_", 3)) {
            continue;
        }
        if (s->array) {
            sb_add(t, "%s %s%s %s[%u];\n", keyword, sb_precision(s), type, s->name, s->array);
        } else {
            sb_add(t, "%s %s%s %s;\n", keyword, sb_precision(s), type, s->name);
        }
    }
}

static const struct sb_sym *sb_sym_named(const struct sb_shader *sh, unsigned qualifier, const char *name)
{
    int i;
    for (i = 0; sh && i < sh->nsyms; i++) {
        if (sh->syms[i].qualifier == qualifier && !strcmp(sh->syms[i].name, name)) {
            return &sh->syms[i];
        }
    }
    return NULL;
}

/*
 * The unit's materials call a colour CO (uniforms CO, CO_TOP, CO_FLOOR...) and a colour a
 * vertex stage hands on base_co, mixed_co, cm or mc.
 */
static int sb_is_colour3(const struct sb_sym *s)
{
    return s->type == SB_VEC3 && !s->array && !sb_has(s, "coord")
        && (sb_has(s, "co") || !strcmp(s->name, "cm") || !strcmp(s->name, "mc"));
}

/* The n-th vec3 uniform whose name starts with CO. */
static const struct sb_sym *sb_co_uniform(const struct sb_shader *sh, int n)
{
    int i;
    for (i = 0; sh && i < sh->nsyms; i++) {
        const struct sb_sym *s = &sh->syms[i];
        if (!s->builtin && s->qualifier == SB_UNIFORM && s->type == SB_VEC3 && !s->array
            && s->name[0] == 'C' && s->name[1] == 'O' && (s->name[2] == 0 || s->name[2] == '_') && n-- == 0) {
            return s;
        }
    }
    return NULL;
}

/* What a varying carries, from the attributes: the one of its type with its name, else by kind. */
static void sb_varying_value(struct sb_text *t, const struct sb_shader *vs, const struct sb_sym *v)
{
    const struct sb_sym *a = NULL;
    int i;
    for (i = 0; i < vs->nsyms && !a; i++) {
        const struct sb_sym *s = &vs->syms[i];
        if (s->qualifier == SB_ATTRIBUTE && s->type == v->type && !s->array && sb_same_stem(s, v)) {
            a = s;
        }
    }
    if (!a && v->type == SB_VEC2) {
        a = sb_pick(vs, SB_ATTRIBUTE, SB_VEC2, "tex");
        if (!a) a = sb_pick(vs, SB_ATTRIBUTE, SB_VEC2, "uv");
        if (!a) a = sb_pick(vs, SB_ATTRIBUTE, SB_VEC2, NULL);
    }
    if (!a && v->type == SB_VEC4 && sb_has(v, "col")) {
        a = sb_pick(vs, SB_ATTRIBUTE, SB_VEC4, "col");
        if (!a) a = sb_pick(vs, SB_UNIFORM, SB_VEC4, "col");
    }
    if (!a && v->type == SB_VEC3 && sb_has(v, "norm")) {
        a = sb_pick(vs, SB_ATTRIBUTE, SB_VEC3, "norm");
    }
    if (!a && sb_is_colour3(v) && sb_co_uniform(vs, 0)) {
        /* A colour from this stage's own: the one it has, or from the first to the second
         * along the vertex colour (a floor and a top colour). */
        const struct sb_sym *c0 = sb_co_uniform(vs, 0), *c1 = sb_co_uniform(vs, 1);
        const struct sb_sym *vc = sb_pick(vs, SB_ATTRIBUTE, SB_VEC4, "col");
        if (c1 && vc) sb_add(t, "  %s = mix(%s, %s, %s.r);\n", v->name, c0->name, c1->name, vc->name);
        else sb_add(t, "  %s = %s;\n", v->name, c1 ? c1->name : c0->name);
        return;
    }
    if (a) {
        sb_add(t, "  %s = %s;\n", v->name, a->name);
    } else if (v->type == SB_VEC3 && sb_has(v, "norm")) {
        sb_add(t, "  %s = vec3(0.0, 0.0, 1.0);\n", v->name);
    } else if (v->type == SB_VEC2) {
        sb_add(t, "  %s = vec2(0.0);\n", v->name);
    } else if (v->type == SB_INT) {
        sb_add(t, "  %s = 0;\n", v->name);
    } else {
        sb_add(t, "  %s = %s(1.0);\n", v->name, sb_type(v->type));
    }
}

static char *sb_vertex_source(const struct sb_shader *vs)
{
    struct sb_text t = { NULL, 0, 0 };
    const struct sb_sym *pos, *m;
    char p[SB_NAME + 32];
    int i;

    sb_add(&t, "/* made from the interface of binary %016llx */\n", (unsigned long long)vs->hash);
    sb_declare(&t, vs, SB_ATTRIBUTE, "attribute");
    sb_declare(&t, vs, SB_UNIFORM, "uniform");
    sb_declare(&t, vs, SB_VERT_OUT, "varying");
    sb_add(&t, "void main() {\n");

    pos = sb_pick(vs, SB_ATTRIBUTE, SB_VEC4, "pos");
    if (!pos) pos = sb_pick(vs, SB_ATTRIBUTE, SB_VEC3, "pos");
    if (!pos) pos = sb_pick(vs, SB_ATTRIBUTE, SB_VEC2, "pos");
    if (!pos) pos = sb_pick(vs, SB_ATTRIBUTE, SB_VEC4, "vert");
    if (!pos) pos = sb_pick(vs, SB_ATTRIBUTE, SB_VEC3, "vert");
    if (!pos) pos = sb_pick(vs, SB_ATTRIBUTE, SB_VEC4, NULL);
    if (!pos) pos = sb_pick(vs, SB_ATTRIBUTE, SB_VEC3, NULL);
    if (!pos) pos = sb_pick(vs, SB_ATTRIBUTE, SB_VEC2, NULL);
    if (!pos) {
        snprintf(p, sizeof p, "vec4(0.0, 0.0, 0.0, 1.0)");
    } else if (pos->type == SB_VEC4) {
        snprintf(p, sizeof p, "%s", pos->name);
    } else if (pos->type == SB_VEC3) {
        snprintf(p, sizeof p, "vec4(%s, 1.0)", pos->name);
    } else {
        snprintf(p, sizeof p, "vec4(%s, 0.0, 1.0)", pos->name);
    }
    m = sb_pick(vs, SB_UNIFORM, SB_MAT4, "mvp");
    if (!m) m = sb_pick(vs, SB_UNIFORM, SB_MAT4, "modelviewproj");
    if (!m) m = sb_pick(vs, SB_UNIFORM, SB_MAT4, "worldviewproj");
    if (m) {
        sb_add(&t, "  gl_Position = %s * %s;\n", m->name, p);
    } else {
        const struct sb_sym *proj = sb_pick(vs, SB_UNIFORM, SB_MAT4, "proj");
        const struct sb_sym *view = sb_pick(vs, SB_UNIFORM, SB_MAT4, "view");
        const struct sb_sym *model = sb_pick(vs, SB_UNIFORM, SB_MAT4, "model");
        if (!model) model = sb_pick(vs, SB_UNIFORM, SB_MAT4, "world");
        if (view == proj || view == model) view = NULL;   /* one name holding two of the words */
        if (model == proj) model = NULL;
        if (!proj && !view && !model) proj = sb_pick(vs, SB_UNIFORM, SB_MAT4, NULL);
        sb_add(&t, "  gl_Position = ");
        if (proj) sb_add(&t, "%s * ", proj->name);
        if (view) sb_add(&t, "%s * ", view->name);
        if (model) sb_add(&t, "%s * ", model->name);
        sb_add(&t, "%s;\n", p);
    }
    for (i = 0; i < vs->nsyms; i++) {
        const struct sb_sym *v = &vs->syms[i];
        if (v->qualifier == SB_VERT_OUT && !v->builtin && sb_type(v->type) && !v->array && strncmp(v->name, "gl_", 3)) {
            sb_varying_value(&t, vs, v);
        }
    }
    sb_add(&t, "}\n");
    return t.s;
}

static char *sb_fragment_source(const struct sb_shader *fs, const struct sb_shader *vs)
{
    struct sb_text t = { NULL, 0, 0 };
    const struct sb_sym *sampler, *tc = NULL, *c;
    int i, known = 0;

    sb_add(&t, "/* made from the interface of binary %016llx */\n", (unsigned long long)fs->hash);
    sb_add(&t, "precision mediump float;\n");
    sb_declare(&t, fs, SB_UNIFORM, "uniform");
    /* A varying the vertex stage does not write under that name and type is a constant here. */
    for (i = 0; i < fs->nsyms; i++) {
        const struct sb_sym *v = &fs->syms[i];
        const struct sb_sym *out = sb_sym_named(vs, SB_VERT_OUT, v->name);
        const char *type = sb_type(v->type);
        if (v->qualifier != SB_FRAG_IN || v->builtin || !type || !strncmp(v->name, "gl_", 3)) {
            continue;
        }
        if (out && out->type == v->type && out->array == v->array) {
            if (v->array) sb_add(&t, "varying %s%s %s[%u];\n", sb_precision(v), type, v->name, v->array);
            else sb_add(&t, "varying %s%s %s;\n", sb_precision(v), type, v->name);
        } else if (!v->array) {
            sb_add(&t, "const %s%s %s = %s(%s);\n", sb_precision(v), type, v->name, type, v->type == SB_INT ? "0" : "1.0");
        }
    }
    sb_add(&t, "void main() {\n  vec4 c = vec4(1.0);\n");

    sampler = sb_pick(fs, SB_UNIFORM, SB_SAMPLER2D, NULL);
    if (!sampler) sampler = sb_pick(fs, SB_UNIFORM, SB_SAMPLEREXT, NULL);
    if (sampler) {
        tc = sb_pick(fs, SB_FRAG_IN, SB_VEC2, "tex");
        if (!tc) tc = sb_pick(fs, SB_FRAG_IN, SB_VEC2, "uv");
        if (!tc) tc = sb_pick(fs, SB_FRAG_IN, SB_VEC2, NULL);
        if (tc) {
            sb_add(&t, "  c = texture2D(%s, %s);\n", sampler->name, tc->name);
            known = 1;
        }
    }
    c = sb_pick(fs, SB_FRAG_IN, SB_VEC4, "col");
    if (!c) c = sb_pick(fs, SB_UNIFORM, SB_VEC4, "col");
    if (c) {
        sb_add(&t, "  c *= %s;\n", c->name);
        known = 1;
    } else {
        /* A colour the vertex stage hands on, else this stage's own. */
        for (i = 0; i < fs->nsyms && !c; i++) {
            const struct sb_sym *v = &fs->syms[i];
            if (v->qualifier == SB_FRAG_IN && !v->builtin && sb_is_colour3(v)) c = v;
        }
        if (!c) c = sb_pick(fs, SB_UNIFORM, SB_VEC3, "col");
        if (!c) c = sb_co_uniform(fs, 0);
        if (c) {
            sb_add(&t, "  c.rgb *= %s;\n", c->name);
            known = 1;
        }
    }
    c = sb_pick(fs, SB_UNIFORM, SB_FLOAT, "bright");
    if (!c) c = sb_pick(fs, SB_UNIFORM, SB_FLOAT, "intensity");
    if (c) sb_add(&t, "  c.rgb *= %s;\n", c->name);
    c = sb_pick(fs, SB_UNIFORM, SB_FLOAT, "alpha");
    if (!c) c = sb_pick(fs, SB_UNIFORM, SB_FLOAT, "opacity");
    if (c) sb_add(&t, "  c.a *= %s;\n", c->name);
    /* Neither a picture nor a colour is known: nothing, not a white shape. */
    if (!known) sb_add(&t, "  c = vec4(0.0);\n");
    sb_add(&t, "  gl_FragColor = c;\n}\n");
    return t.s;
}

/* ---- replacements written for one binary ---- */

static char *sb_read_file(const char *dir, uint64_t hash)
{
    char path[256];
    struct stat st;
    char *text;
    int fd;
    snprintf(path, sizeof path, "%s/%016llx.glsl", dir, (unsigned long long)hash);
    fd = open(path, O_RDONLY);
    if (fd < 0) {
        return NULL;
    }
    if (fstat(fd, &st) != 0 || st.st_size <= 0 || st.st_size > 256 * 1024 || !(text = malloc((size_t)st.st_size + 1))) {
        close(fd);
        return NULL;
    }
    if (read(fd, text, (size_t)st.st_size) != (ssize_t)st.st_size) {
        free(text);
        close(fd);
        return NULL;
    }
    text[st.st_size] = 0;
    close(fd);
    return text;
}

static char *sb_replacement(uint64_t hash)
{
    const char *dir = getenv("NBT_SIM_SHADER_DIR");
    char *text = sb_read_file(dir && *dir ? dir : "/tmp/shaders", hash);
    return text ? text : sb_read_file("/proc/boot/hmi/shaders", hash);
}

static void sb_dump(uint64_t hash, const char *text)
{
    char path[96];
    int fd;
    mkdir("/tmp/shaders-gen", 0755);
    snprintf(path, sizeof path, "/tmp/shaders-gen/%016llx.glsl", (unsigned long long)hash);
    fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd >= 0) {
        (void)write(fd, text, strlen(text));
        close(fd);
    }
}

/* Gives the host a source for one stage and compiles it. Returns what the source was. */
static const char *sb_compile(const struct sb_shader *sh, const struct sb_shader *vs)
{
    static int dump = -1;
    const char *origin = "replacement";
    char *text = sb_replacement(sh->hash);
    const GLchar *strings[1];
    GLint ok = 0;

    if (dump < 0) {
        const char *e = getenv("NBT_SIM_SHADER_DUMP");
        dump = e && *e && *e != '0';
    }
    if (!text) {
        origin = "interface";
        text = sh->fragment ? sb_fragment_source(sh, vs) : sb_vertex_source(sh);
        if (text && dump) {
            sb_dump(sh->hash, text);
        }
    }
    if (!text) {
        return "no memory";
    }
    strings[0] = text;
    nbtgl_special_glShaderSource(sh->id, 1, strings, NULL);
    enc_glCompileShader(sh->id);
    enc_glGetShaderiv(sh->id, 0x8B81 /* GL_COMPILE_STATUS */, &ok);
    if (!ok) {
        char info[400];
        GLsizei n = 0;
        info[0] = 0;
        enc_glGetShaderInfoLog(sh->id, (GLsizei)sizeof info - 1, &n, info);
        info[n > 0 && n < (GLsizei)sizeof info ? n : 0] = 0;
        sb_log("shader %016llx (%s, %s) does not compile: %s", (unsigned long long)sh->hash,
               sh->fragment ? "fragment" : "vertex", origin, info);
    }
    free(text);
    return origin;
}

/* ---- the GL calls ---- */

GL_APICALL void GL_APIENTRY glShaderBinary(GLsizei count, const GLuint *shaders, GLenum binaryFormat, const void *binary, GLsizei length)
{
    struct sb_shader *sh;
    if (count != 1 || !shaders || binaryFormat != SB_FORMAT_SGX || !binary || length <= 0) {
        enc_glShaderBinary(count, shaders, binaryFormat, binary, length);
        return;
    }
    sh = calloc(1, sizeof *sh);
    if (!sh || !sb_parse(binary, (size_t)length, sh)) {
        free(sh);
        sb_log("shader %u: a binary of %d bytes the simulator does not read", shaders[0], (int)length);
        enc_glShaderBinary(count, shaders, binaryFormat, binary, length);
        return;
    }
    sb_drop(shaders[0]);
    sh->id = shaders[0];
    sh->hash = sb_fnv(binary, (size_t)length);
    sh->next = g_sb_shaders;
    g_sb_shaders = sh;
}

GL_APICALL void GL_APIENTRY glAttachShader(GLuint program, GLuint shader)
{
    if (sb_find(shader)) {
        struct sb_attach *a = malloc(sizeof *a);
        if (a) {
            a->program = program;
            a->shader = shader;
            a->next = g_sb_attached;
            g_sb_attached = a;
        }
    }
    enc_glAttachShader(program, shader);
}

GL_APICALL void GL_APIENTRY glDetachShader(GLuint program, GLuint shader)
{
    struct sb_attach **pp = &g_sb_attached;
    struct sb_shader *sh;
    while (*pp) {
        if ((*pp)->program == program && (*pp)->shader == shader) {
            struct sb_attach *a = *pp;
            *pp = a->next;
            free(a);
            break;
        }
        pp = &(*pp)->next;
    }
    sh = sb_find(shader);
    if (sh && sh->deleted && !sb_is_attached(shader)) {
        sb_drop(shader);
    }
    enc_glDetachShader(program, shader);
}

GL_APICALL void GL_APIENTRY glDeleteShader(GLuint shader)
{
    struct sb_shader *sh = sb_find(shader);
    if (sh) {
        if (sb_is_attached(shader)) {
            sh->deleted = 1;           /* the object lives on in its programs */
        } else {
            sb_drop(shader);
        }
    }
    enc_glDeleteShader(shader);
}

GL_APICALL void GL_APIENTRY glLinkProgram(GLuint program)
{
    struct sb_shader *vs = NULL, *fs = NULL;
    struct sb_attach *a;
    for (a = g_sb_attached; a; a = a->next) {
        struct sb_shader *sh = a->program == program ? sb_find(a->shader) : NULL;
        if (sh && sh->fragment) {
            fs = sh;
        } else if (sh) {
            vs = sh;
        }
    }
    if (vs || fs) {
        /* Both stages for this pair, each time: a stage shared with another program keeps
         * what that program was linked with. */
        const char *vo = vs ? sb_compile(vs, vs) : "-", *fo = fs ? sb_compile(fs, vs) : "-";
        GLint ok = 0;
        enc_glLinkProgram(program);
        enc_glGetProgramiv(program, 0x8B82 /* GL_LINK_STATUS */, &ok);
        if (ok) {
            sb_log("program %u: vertex %016llx (%s) fragment %016llx (%s) linked", program,
                   (unsigned long long)(vs ? vs->hash : 0), vo, (unsigned long long)(fs ? fs->hash : 0), fo);
        } else {
            char info[300];
            GLsizei n = 0;
            info[0] = 0;
            enc_glGetProgramInfoLog(program, (GLsizei)sizeof info - 1, &n, info);
            info[n > 0 && n < (GLsizei)sizeof info ? n : 0] = 0;
            sb_log("program %u: vertex %016llx (%s) fragment %016llx (%s) does not link: %s", program,
                   (unsigned long long)(vs ? vs->hash : 0), vo, (unsigned long long)(fs ? fs->hash : 0), fo, info);
        }
        return;
    }
    enc_glLinkProgram(program);
}
