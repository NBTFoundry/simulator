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
 *      $NBT_SIM_SHADER_DIR (default /tmp/shaders), then /proc/boot/hmi/shaders
 *      (Linux: /nbt-sim/shaders),
 *      file <hash>.glsl, <hash> = 16 hex digits, FNV-1a 64 of the binary;
 *   2. else a shader made from the interface alone: position through the matrices it
 *      names, texture by its first sampler and coordinate, colour by what it calls colour
 *      (the unit's materials: CO uniforms, base_co/mixed_co/cm/mc from the vertex stage);
 *      a shape with neither a picture nor a colour known is not drawn. The 3D vehicles'
 *      materials (a normal, the world matrix, the camera) are lit: their base colour by
 *      the light they name, their EnvTex by the reflection, glass see-through.
 *
 * NBT's iDrive has binaries for its NVIDIA GPU (format 0x890B), and BMW ships each one's
 * GLSL: beside it (<name>.shd, <name>.glsl in /opt/hmi/data/ro/common/shader) or in the
 * same record of a 3D scene's file (.nfx). The same bytes name the source, given to the
 * host as it is.
 *
 * Nothing of the binary's machine code is read. /tmp/sim-shaders.log lists every program
 * (hashes, where each source came from, compile and link results); with
 * NBT_SIM_SHADER_DUMP=1 the generated sources are written next to it
 * (/tmp/shaders-gen/<hash>.glsl), ready to be edited into replacements.
 */
#include <ctype.h>
#include <dirent.h>
#include <stdarg.h>
#include <sys/stat.h>

#define SB_FORMAT_SGX 0x8C0Au
#define SB_FORMAT_NV  0x890Bu
#define SB_NV_SHADERS "/opt/hmi/data/ro/common/shader"
#ifdef __linux__
#define SB_SHADERS "/nbt-sim/shaders"
#else
#define SB_SHADERS "/proc/boot/hmi/shaders"
#endif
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

/* With NBT_SIM_GL_STATS: every uniform and attribute is used, by nothing the eye sees, so that
 * none is dropped by the compiler and the statistics show what the program is given. */
static void sb_touch(struct sb_text *t, const struct sb_shader *sh, const char *into)
{
    const char *e = getenv("NBT_SIM_GL_STATS");
    int i;
    if (!e || !*e || *e == '0') {
        return;
    }
    for (i = 0; i < sh->nsyms; i++) {
        const struct sb_sym *s = &sh->syms[i];
        const char *of = s->type == SB_FLOAT ? "" : s->type <= SB_VEC4 ? ".x" : s->type == SB_MAT4 ? "[0].x" : NULL;
        if (s->builtin || s->array || !of || (s->qualifier != SB_UNIFORM && s->qualifier != SB_ATTRIBUTE)) {
            continue;
        }
        sb_add(t, "  %s += 1.0e-20 * clamp(%s%s, -1.0, 1.0);\n", into, s->name, of);
    }
}

/*
 * The 3D vehicles' materials. The vertex stage hands on (both stages are made here, so what
 * the names hold is this file's choice):
 *   v_BaseShade            the lit base colour,
 *   v_Refl                 x, y: where the reflection meets EnvTex (its rows go from the sky
 *                          to the ground), z: how much it reflects (Fresnel),
 *   varCoordUVColRG        x, y: the picture's coordinate, z: opacity, w: the vertex colour's
 *                          red, the materials' own occlusion,
 *   v_highlight, glasscol  colours to add.
 */
static const struct sb_sym *sb_lit(const struct sb_shader *vs)
{
    const struct sb_sym *shade = sb_sym_named(vs, SB_VERT_OUT, "v_BaseShade");
    return shade && shade->type == SB_VEC3 && sb_sym_named(vs, SB_ATTRIBUTE, "a_Normal")
        && sb_sym_named(vs, SB_UNIFORM, "u_MMatrix") && sb_sym_named(vs, SB_UNIFORM, "u_CameraWorldPosition") ? shade : NULL;
}

static int sb_lit_value(struct sb_text *t, const struct sb_shader *vs, const struct sb_sym *v)
{
    if (!strcmp(v->name, "v_BaseShade")) {
        const struct sb_sym *base = sb_sym_named(vs, SB_UNIFORM, "diffColor");
        const struct sb_sym *light = sb_sym_named(vs, SB_UNIFORM, "LightADir");
        const struct sb_sym *col = sb_sym_named(vs, SB_ATTRIBUTE, "a_Color");
        sb_add(t, "  v_BaseShade = %s", base ? base->name : "vec3(0.04)");
        if (light) sb_add(t, " * (0.25 + 0.75 * max(dot(lit_n, normalize(%s + vec3(0.0, 0.0, 1.0e-4))), 0.0))", light->name);
        else sb_add(t, " * (0.6 + 0.4 * lit_n.z)");
        if (col) sb_add(t, " * clamp(%s.r, 0.0, 1.0)", col->name);
        sb_add(t, ";\n");
    } else if (!strcmp(v->name, "v_Refl") && (v->type == SB_VEC3 || v->type == SB_VEC4)) {
        sb_add(t, "  v_Refl%s = vec3(0.5 + 0.5 * lit_r.x, 0.5 - 0.5 * lit_r.z, 0.15 + 0.85 * pow(1.0 - max(dot(lit_n, lit_v), 0.0), 3.0));\n",
               v->type == SB_VEC4 ? ".xyz" : "");
        if (v->type == SB_VEC4) sb_add(t, "  v_Refl.w = 1.0;\n");
    } else if (!strcmp(v->name, "varCoordUVColRG") && v->type == SB_VEC4) {
        const struct sb_sym *uv = sb_sym_named(vs, SB_ATTRIBUTE, "a_TextureCoordinate");
        const struct sb_sym *col = sb_sym_named(vs, SB_ATTRIBUTE, "a_Color");
        const struct sb_sym *opacity = sb_sym_named(vs, SB_UNIFORM, "u_Opacity");
        sb_add(t, "  varCoordUVColRG = vec4(%s, %s, %s%s);\n", uv && uv->type == SB_VEC2 ? uv->name : "0.0, 0.0",
               opacity ? "u_Opacity" : "1.0", col ? col->name : "1.0", col ? ".r" : "");
    } else if (!strcmp(v->name, "v_highlight") && v->type == SB_VEC3) {
        if (sb_sym_named(vs, SB_UNIFORM, "HighlightColor") && sb_sym_named(vs, SB_UNIFORM, "Highlight"))
            sb_add(t, "  v_highlight = HighlightColor * Highlight;\n");
        else
            sb_add(t, "  v_highlight = vec3(0.0);\n");
    } else if (!strcmp(v->name, "glasscol") && v->type == SB_VEC3) {
        sb_add(t, "  glasscol = vec3(0.0);\n");
    } else {
        return 0;
    }
    return 1;
}

/* Text and pictures of a scrolling list fade out within 1 / u_scrollAreaFadeParameters.y (.w)
 * pixels before its start .x (after its end .z). Which axis scrolls is in the binary's file name
 * only (..._vertex_fadeHorizontal.shd): those binaries, by their hash. */
static int sb_fade_value(struct sb_text *t, const struct sb_shader *vs, const struct sb_sym *v, const char *pos)
{
    static const uint64_t horizontal[] = {
        0x00b485f05a05cbe0u, 0x20595e1eb1ccc2dau, 0x39e610e5fa1cc182u,
        0xb510adf5f9cb1f38u, 0xbefb6913ba4a5acfu, 0xf827c0b16b37982cu,
    };
    const struct sb_sym *area = sb_sym_named(vs, SB_UNIFORM, "u_scrollAreaFadeParameters");
    const struct sb_sym *list = sb_sym_named(vs, SB_UNIFORM, "u_MC1Matrix");
    const char *axis = "z";
    size_t i;
    if (strcmp(v->name, "vFading") || (v->type != SB_VEC2 && v->type != SB_VEC3) || !area || area->type != SB_VEC4
        || !list || list->type != SB_MAT4) {
        return 0;
    }
    for (i = 0; i < sizeof horizontal / sizeof horizontal[0]; i++) {
        if (vs->hash == horizontal[i]) axis = "x";
    }
    sb_add(t, "  float fade_at = (u_MC1Matrix * %s).%s;\n", pos, axis);
    sb_add(t, "  vFading%s = vec2(1.0 + (fade_at - u_scrollAreaFadeParameters.x) * u_scrollAreaFadeParameters.y,\n"
              "    1.0 + (u_scrollAreaFadeParameters.z - fade_at) * u_scrollAreaFadeParameters.w);\n",
           v->type == SB_VEC3 ? ".xy" : "");
    if (v->type == SB_VEC3) sb_add(t, "  vFading.z = 1.0;\n");
    return 1;
}

/* The vehicles' lamps: how bright (lightup) and in which colour (col), off unless a uniform says so. */
static int sb_lamp_value(struct sb_text *t, const struct sb_shader *vs, const struct sb_sym *v)
{
    static const char *const lamps[] = { "lamp1", "lamp2", "indicator", "u_EcoLight" };
    size_t k;
    int i, n = 0;
    if (!strcmp(v->name, "lightup") && v->type == SB_FLOAT) {
        sb_add(t, "  lightup = clamp(0.0");
        for (k = 0; k < sizeof lamps / sizeof lamps[0]; k++) {
            const struct sb_sym *u = sb_sym_named(vs, SB_UNIFORM, lamps[k]);
            if (u && u->type == SB_FLOAT) sb_add(t, " + %s", u->name);
        }
        sb_add(t, ", 0.0, 1.0);\n");
        return 1;
    }
    if (strcmp(v->name, "col") || (v->type != SB_VEC3 && v->type != SB_VEC4)) {
        return 0;
    }
    for (i = 0; i < vs->nsyms; i++) {
        const struct sb_sym *u = &vs->syms[i];
        if (u->qualifier == SB_UNIFORM && u->type == SB_VEC3 && !u->array && sb_has(u, "lightcol")) {
            sb_add(t, n++ ? " + %s" : "  col.rgb = (%s", u->name);
        }
    }
    if (n) {
        const struct sb_sym *eco = sb_sym_named(vs, SB_UNIFORM, "u_EcoLight");
        sb_add(t, eco && eco->type == SB_FLOAT ? ") * u_EcoLight;\n" : ");\n");
        if (v->type == SB_VEC4) sb_add(t, "  col.a = 1.0;\n");
    }
    return n > 0;
}

static void sb_lit_colour(struct sb_text *t, const struct sb_shader *fs)
{
    const struct sb_sym *uv = sb_sym_named(fs, SB_FRAG_IN, "varCoordUVColRG");
    int i;
    sb_add(t, "  c.rgb = %s;\n", sb_sym_named(fs, SB_FRAG_IN, "v_BaseShade") ? "v_BaseShade" : "vec3(0.04)");
    if (uv && sb_sym_named(fs, SB_UNIFORM, "DiffuseTex")) {
        sb_add(t, "  c.rgb *= texture2D(DiffuseTex, varCoordUVColRG.xy).rgb;\n");
    }
    if (sb_sym_named(fs, SB_UNIFORM, "EnvTex") && sb_sym_named(fs, SB_FRAG_IN, "v_Refl")) {
        sb_add(t, "  c.rgb += texture2D(EnvTex, v_Refl.xy).rgb * v_Refl.z%s;\n", uv ? " * clamp(varCoordUVColRG.w, 0.0, 1.0)" : "");
    }
    if (sb_sym_named(fs, SB_FRAG_IN, "v_highlight")) sb_add(t, "  c.rgb += v_highlight;\n");
    if (uv) sb_add(t, "  c.a = varCoordUVColRG.z;\n");
    /* iDrive gives its pictures to the samplers in their order: one the compiler dropped
     * would hand the next its neighbour's picture (a bump map for the reflection). */
    for (i = 0; uv && i < fs->nsyms; i++) {
        const struct sb_sym *s = &fs->syms[i];
        if (s->qualifier == SB_UNIFORM && s->type == SB_SAMPLER2D && !s->array
            && strcmp(s->name, "DiffuseTex") && strcmp(s->name, "EnvTex")) {
            sb_add(t, "  c.r += 1.0e-20 * texture2D(%s, varCoordUVColRG.xy).r;\n", s->name);
        }
    }
}

static char *sb_vertex_source(const struct sb_shader *vs)
{
    struct sb_text t = { NULL, 0, 0 };
    const struct sb_sym *pos, *m;
    char p[SB_NAME + 32];
    int i, lit;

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
    lit = sb_lit(vs) != NULL && pos;
    if (lit) {
        sb_add(&t, "  vec3 lit_n = normalize((u_MMatrix * vec4(a_Normal, 0.0)).xyz);\n"
                   "  vec3 lit_v = normalize(u_CameraWorldPosition - (u_MMatrix * %s).xyz);\n"
                   "  vec3 lit_r = reflect(-lit_v, lit_n);\n", p);
    }
    for (i = 0; i < vs->nsyms; i++) {
        const struct sb_sym *v = &vs->syms[i];
        if (v->qualifier == SB_VERT_OUT && !v->builtin && sb_type(v->type) && !v->array && strncmp(v->name, "gl_", 3)
            && !(lit && sb_lit_value(&t, vs, v)) && !sb_lamp_value(&t, vs, v)
            && !(pos && sb_fade_value(&t, vs, v, p))) {
            sb_varying_value(&t, vs, v);
        }
    }
    sb_touch(&t, vs, "gl_Position.x");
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

    if (vs && sb_lit(vs) && (sb_sym_named(fs, SB_FRAG_IN, "v_BaseShade") || sb_sym_named(fs, SB_FRAG_IN, "varCoordUVColRG"))) {
        sb_lit_colour(&t, fs);
        sb_touch(&t, fs, "c.r");
        sb_add(&t, "  gl_FragColor = c;\n}\n");
        return t.s;
    }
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
    c = sb_sym_named(fs, SB_UNIFORM, "LightOn");
    if (c && c->type == SB_FLOAT) sb_add(&t, "  c.rgb *= LightOn;\n");
    c = sb_sym_named(fs, SB_FRAG_IN, "lightup");
    if (c && c->type == SB_FLOAT) sb_add(&t, "  c.rgb *= lightup;\n");
    c = sb_pick(fs, SB_UNIFORM, SB_FLOAT, "alpha");
    if (!c) c = sb_pick(fs, SB_UNIFORM, SB_FLOAT, "opacity");
    if (c) sb_add(&t, "  c.a *= %s;\n", c->name);
    c = sb_sym_named(fs, SB_FRAG_IN, "vFading");
    if (c && (c->type == SB_VEC2 || c->type == SB_VEC3)) {
        sb_add(&t, "  c.a *= clamp(vFading.x, 0.0, 1.0) * clamp(vFading.y, 0.0, 1.0);\n");
    }
    /* Neither a picture nor a colour is known: nothing, not a white shape. */
    if (!known) sb_add(&t, "  c = vec4(0.0);\n");
    sb_touch(&t, fs, "c.r");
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
    return text ? text : sb_read_file(SB_SHADERS, hash);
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

/* ---- NVIDIA binaries: the source beside the file ---- */

static char *sb_read(const char *path, size_t *size)
{
    struct stat st;
    char *data = NULL;
    int fd = open(path, O_RDONLY);
    if (fd >= 0 && fstat(fd, &st) == 0 && st.st_size > 0 && st.st_size < 1 << 20 && (data = malloc((size_t)st.st_size + 1))) {
        ssize_t n = read(fd, data, (size_t)st.st_size);
        if (n != (ssize_t)st.st_size) {
            free(data);
            data = NULL;
        } else {
            data[n] = 0;
            *size = (size_t)n;
        }
    }
    if (fd >= 0) {
        close(fd);
    }
    return data;
}

/*
 * The 3D scenes' own shaders. A scene file (<name>.nfx) is "ME", the packed length (big
 * endian), then the unpacked length (little endian) and the data in NRV2D form (the UCL
 * library's published format). Unpacked it is a list of records; a shader's record is
 *   "SHDR", length, name, length of the binaries together, vertex binary, fragment binary,
 *   (a block of parameters,) vertex source, fragment source
 * with each part behind its 32-bit length. The shaders come first, so the start of a file
 * is enough.
 */
#define SB_NV_SCENES "/opt/hmi/data/ro"
#define SB_NV_START (160u << 10)

struct sb_nv {
    struct sb_nv *next;
    uint64_t hash;
    char *text;
};

static struct sb_nv *g_sb_nv;

struct sb_bits {
    const uint8_t *in;
    size_t len, pos;
    unsigned buffer;
};

static unsigned sb_bit(struct sb_bits *b)
{
    if (b->buffer & 0x7f) {
        b->buffer <<= 1;
    } else {
        b->buffer = (b->pos < b->len ? b->in[b->pos] : 0) * 2u + 1;
        b->pos++;
    }
    return b->buffer >> 8 & 1;
}

/* Unpacks up to `room` bytes; what was unpacked before the end of `in` or an error counts. */
static size_t sb_nrv2d(const uint8_t *in, size_t len, uint8_t *out, size_t room)
{
    struct sb_bits b = {in, len, 0, 0};
    size_t n = 0, last = 1;
    for (;;) {
        uint32_t off = 1, count;
        while (sb_bit(&b)) {
            if (b.pos >= len || n >= room) {
                return n;
            }
            out[n++] = in[b.pos++];
        }
        for (;;) {
            off = off * 2 + sb_bit(&b);
            if (sb_bit(&b)) {
                break;
            }
            off = (off - 1) * 2 + sb_bit(&b);
            if (b.pos >= len) {
                return n;
            }
        }
        if (off == 2) {
            off = (uint32_t)last;
            count = sb_bit(&b);
        } else {
            if (b.pos >= len) {
                return n;
            }
            off = (off - 3) * 256 + in[b.pos++];
            if (off == 0xffffffffu) {
                return n;
            }
            count = ~off & 1;
            off = (off >> 1) + 1;
            last = off;
        }
        count = count * 2 + sb_bit(&b);
        if (!count) {
            count = 1;
            do {
                count = count * 2 + sb_bit(&b);
            } while (!sb_bit(&b) && b.pos < len);
            count += 2;
        }
        count += (off > 0x500) + 1;
        if (off > n) {
            return n;
        }
        while (count--) {
            if (n >= room) {
                return n;
            }
            out[n] = out[n - off];
            n++;
        }
    }
}

static uint32_t sb_u32(const uint8_t *p)
{
    return p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void sb_nv_keep(const uint8_t *binary, size_t size, const uint8_t *text, size_t length)
{
    uint64_t hash = sb_fnv(binary, size);
    struct sb_nv *s;
    for (s = g_sb_nv; s; s = s->next) {
        if (s->hash == hash) {
            return;
        }
    }
    s = malloc(sizeof *s);
    if (s && (s->text = malloc(length + 1))) {
        memcpy(s->text, text, length);
        s->text[length] = 0;
        s->hash = hash;
        s->next = g_sb_nv;
        g_sb_nv = s;
    } else {
        free(s);
    }
}

/* The shaders of one unpacked scene. Returns how many records it read. */
static int sb_nv_records(const uint8_t *d, size_t size)
{
    size_t i = 0;
    int records = 0;
    while (i + 12 <= size) {
        const uint8_t *part[6];
        uint32_t len[6], record;
        size_t at, end;
        int n = 0;
        if (memcmp(d + i, "SHDR", 4) != 0) {
            i++;
            continue;
        }
        record = sb_u32(d + i + 4);
        at = i + 8;
        end = at + record;
        i += 4;
        if (record > size || end > size) {
            continue;
        }
        at += 4 + (size_t)sb_u32(d + at);              /* the name */
        at += 4;                                       /* the binaries' length together */
        while (at + 4 <= end && n < 6) {
            len[n] = sb_u32(d + at);
            at += 4;
            if (len[n] > end - at) {
                break;
            }
            part[n] = d + at;
            at += len[n++];
        }
        if (at == end && n >= 4) {
            sb_nv_keep(part[0], len[0], part[n - 2], len[n - 2]);
            sb_nv_keep(part[1], len[1], part[n - 1], len[n - 1]);
            i = end;
            records++;
        }
    }
    return records;
}

static void sb_nv_scan(const char *folder, int depth, uint8_t *in, uint8_t *out, int *files, int *records)
{
    struct dirent *e;
    DIR *dir = opendir(folder);
    while (dir && (e = readdir(dir))) {
        char path[256];
        struct stat st;
        size_t name = strlen(e->d_name);
        if (e->d_name[0] == '.' || (size_t)snprintf(path, sizeof path, "%s/%s", folder, e->d_name) >= sizeof path) {
            continue;
        }
        if (name > 4 && strcmp(e->d_name + name - 4, ".nfx") == 0) {
            int fd = open(path, O_RDONLY);
            ssize_t n = fd >= 0 ? read(fd, in, SB_NV_START) : -1;
            if (n > 10 && in[0] == 'M' && in[1] == 'E') {
                *records += sb_nv_records(out, sb_nrv2d(in + 10, (size_t)n - 10, out, SB_NV_START));
                ++*files;
            }
            if (fd >= 0) {
                close(fd);
            }
        } else if (depth > 0 && stat(path, &st) == 0 && S_ISDIR(st.st_mode)) {
            sb_nv_scan(path, depth - 1, in, out, files, records);
        }
    }
    if (dir) {
        closedir(dir);
    }
}

/* The source the scene files hold for this binary, NULL if none does. */
static const char *sb_nv_scene_source(const void *binary, size_t length)
{
    static int scanned;
    uint64_t hash = sb_fnv(binary, length);
    const struct sb_nv *s;
    if (!scanned) {
        uint8_t *room = malloc(2 * SB_NV_START);
        int files = 0, records = 0;
        scanned = 1;
        if (room) {
            sb_nv_scan(SB_NV_SCENES, 5, room, room + SB_NV_START, &files, &records);
            free(room);
        }
        sb_log("scenes: %d files in " SB_NV_SCENES ", %d shaders", files, records);
    }
    for (s = g_sb_nv; s; s = s->next) {
        if (s->hash == hash) {
            return s->text;
        }
    }
    return NULL;
}

static void sb_nv_shader(GLuint shader, const void *binary, size_t length)
{
    char path[256], *text = NULL;
    const GLchar *strings[1];
    struct dirent *e;
    GLint ok = 0;
    DIR *dir = opendir(SB_NV_SHADERS);
    while (dir && !text && (e = readdir(dir))) {
        size_t stem = strlen(e->d_name), size = 0;
        char *data;
        if (stem < 5 || strcmp(e->d_name + stem - 4, ".shd") != 0) {
            continue;
        }
        snprintf(path, sizeof path, SB_NV_SHADERS "/%s", e->d_name);
        data = sb_read(path, &size);
        if (data && size == length && memcmp(data, binary, size) == 0) {
            snprintf(path, sizeof path, SB_NV_SHADERS "/%.*s.glsl", (int)stem - 4, e->d_name);
            text = sb_read(path, &size);
        }
        free(data);
    }
    if (dir) {
        closedir(dir);
    }
    strings[0] = text;
    if (!text) {
        strings[0] = sb_nv_scene_source(binary, length);
        snprintf(path, sizeof path, "%016llx from a scene", (unsigned long long)sb_fnv(binary, length));
    }
    if (!strings[0]) {
        sb_log("shader %u: a binary of %u bytes with no source on the unit", shader, (unsigned)length);
        return;
    }
    nbtgl_special_glShaderSource(shader, 1, strings, NULL);
    enc_glCompileShader(shader);
    enc_glGetShaderiv(shader, 0x8B81 /* GL_COMPILE_STATUS */, &ok);
    if (ok) {
        sb_log("shader %u: %s", shader, path);
    } else {
        char info[400];
        GLsizei n = 0;
        info[0] = 0;
        enc_glGetShaderInfoLog(shader, (GLsizei)sizeof info - 1, &n, info);
        info[n > 0 && n < (GLsizei)sizeof info ? n : 0] = 0;
        sb_log("shader %u: %s does not compile: %s", shader, path, info);
    }
    free(text);
}

/* ---- the GL calls ---- */

GL_APICALL void GL_APIENTRY glShaderBinary(GLsizei count, const GLuint *shaders, GLenum binaryFormat, const void *binary, GLsizei length)
{
    struct sb_shader *sh;
    if (count == 1 && shaders && binaryFormat == SB_FORMAT_NV && binary && length > 0) {
        sb_nv_shader(shaders[0], binary, (size_t)length);
        return;
    }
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
