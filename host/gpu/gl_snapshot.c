/* SPDX-License-Identifier: MPL-2.0 */
/*
 * The guest's GL objects and state saved and made again (gl_snapshot.h).
 *
 * Everything is asked of the driver, nothing is noted while the unit runs, but for the sources
 * of linked programs. The driver has to give OpenGL ES 3.1 for the asking (Mesa does for an
 * ES 2 context).
 *
 * Names: the guest has them in its memory, so an object must get the one it had. A new share
 * group gives them out from 1 on: up to the highest one in use all are taken, the ones not
 * wanted are given back at the end. (In the old one a driver may never give a name out again.)
 * Uniform locations, which the guest has too, are the driver's own: compared after a link.
 */
#include "gl_snapshot.h"

#include <GLES3/gl31.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAX_NAME 0x40000u /* names looked at */
#define MAX_LEVELS 15
#define MAX_UNITS 32
#define MAX_ATTRIBS 16
#define MAX_SHADERS 8

#ifndef GL_BGRA_EXT
#define GL_BGRA_EXT 0x80E1
#endif

static char g_error[256];

const char *glsnap_error(void) { return g_error; }

static int fail(const char *format, ...)
{
    va_list args;
    va_start(args, format);
    vsnprintf(g_error, sizeof g_error, format, args);
    va_end(args);
    return -1;
}

static void no_errors(void)
{
    while (glGetError() != GL_NO_ERROR) {
    }
}

int glsnap_put(gzFile f, const void *data, size_t bytes)
{
    if (bytes && gzfwrite(data, 1, bytes, f) != bytes) return fail("the file cannot be written");
    return 0;
}

int glsnap_get(gzFile f, void *data, size_t bytes)
{
    if (bytes && gzfread(data, 1, bytes, f) != bytes) return fail("the file ends too early");
    return 0;
}

static int put_int(gzFile f, GLint v) { return glsnap_put(f, &v, sizeof v); }

/* An integer of the file, at most `most`. */
static int get_count(gzFile f, GLint most, GLint *v)
{
    if (glsnap_get(f, v, sizeof *v)) return -1;
    return *v < 0 || *v > most ? fail("a count of %d in the file", *v) : 0;
}

/* --- names --- */

struct Names {
    GLuint *id;
    size_t n, cap;
};

static int add_name(struct Names *names, GLuint id)
{
    if (names->n == names->cap) {
        const size_t cap = names->cap ? names->cap * 2 : 256;
        GLuint *p = (GLuint *)realloc(names->id, cap * sizeof *p);
        if (!p) return fail("no memory");
        names->id = p;
        names->cap = cap;
    }
    names->id[names->n++] = id;
    return 0;
}

typedef void (GL_APIENTRY *FnGen)(GLsizei, GLuint *);
typedef void (GL_APIENTRY *FnDelete)(GLsizei, const GLuint *);
typedef GLboolean (GL_APIENTRY *FnIs)(GLuint);

struct Kind {
    FnGen gen;
    FnDelete del;
    FnIs is;
};
static const struct Kind kTexture = { glGenTextures, glDeleteTextures, glIsTexture };
static const struct Kind kBuffer = { glGenBuffers, glDeleteBuffers, glIsBuffer };
static const struct Kind kRenderbuffer = { glGenRenderbuffers, glDeleteRenderbuffers, glIsRenderbuffer };
static const struct Kind kFramebuffer = { glGenFramebuffers, glDeleteFramebuffers, glIsFramebuffer };

/* The names in use, and among them those given out and not used yet: up to the highest one in
 * use, whatever the driver does not give out now. */
static int names_in_use(const struct Kind *k, GLuint own, struct Names *used)
{
    GLuint last = 0;
    uint8_t *free_name;
    for (GLuint id = 1; id < MAX_NAME; ++id)
        if (k->is(id)) last = id;
    if (!(free_name = (uint8_t *)calloc(1, last + 1u))) return fail("no memory");
    struct Names taken = { 0 };
    int rc = 0;
    for (GLuint tried = 0; rc == 0 && tried <= last; ++tried) {
        GLuint id = 0;
        k->gen(1, &id);
        if (id == 0) break;
        rc = add_name(&taken, id);
        if (id > last) break;
        free_name[id] = 1;
    }
    k->del((GLsizei)taken.n, taken.id);
    for (GLuint id = 1; rc == 0 && id <= last; ++id)
        if (!free_name[id] && id != own) rc = add_name(used, id);
    free(taken.id);
    free(free_name);
    return rc;
}

static int save_names(gzFile f, const struct Names *names)
{
    return put_int(f, (GLint)names->n) || glsnap_put(f, names->id, names->n * sizeof *names->id) ? -1 : 0;
}

/* The file's names taken. */
static int load_names(gzFile f, const struct Kind *k, struct Names *names)
{
    GLint n;
    if (get_count(f, MAX_NAME, &n)) return -1;
    names->id = (GLuint *)malloc(((size_t)n + 1) * sizeof *names->id);
    if (!names->id) return fail("no memory");
    names->n = names->cap = (size_t)n;
    if (glsnap_get(f, names->id, names->n * sizeof *names->id)) return -1;
    if (n == 0) return 0;
    const GLuint last = names->id[n - 1]; /* they are in order */
    uint8_t *got = (uint8_t *)calloc(1, last + 1u);
    struct Names spare = { 0 };
    int rc = got && last < MAX_NAME ? 0 : fail("no memory");
    for (GLuint tried = 0; rc == 0 && tried <= last; ++tried) {
        GLuint id = 0;
        k->gen(1, &id);
        if (id == 0 || id > last) {
            if (id) rc = add_name(&spare, id);
            break;
        }
        got[id] = 1;
    }
    for (GLint i = 0; rc == 0 && i < n; ++i) {
        const GLuint id = names->id[i];
        if (id == 0 || id > last) rc = fail("the names are damaged");
        else got[id] = 2; /* one not given out here is made by its first binding */
    }
    for (GLuint id = 1; rc == 0 && id <= last; ++id)
        if (got[id] == 1) rc = add_name(&spare, id);
    k->del((GLsizei)spare.n, spare.id);
    free(spare.id);
    free(got);
    return rc;
}

/* --- reading a texture back --- */

static GLuint g_read_fbo, g_draw_fbo, g_draw_tex, g_draw_prog;

static GLuint sampling_program(void)
{
    static const char *const kVertex =
        "#version 300 es\n"
        "void main() { gl_Position = vec4(float(gl_VertexID & 1) * 4.0 - 1.0, float(gl_VertexID >> 1) * 4.0 - 1.0, 0.0, 1.0); }\n";
    static const char *const kFragment =
        "#version 300 es\n"
        "precision highp float;\n"
        "uniform highp sampler2D t;\n"
        "out vec4 c;\n"
        "void main() { c = texelFetch(t, ivec2(gl_FragCoord.xy), 0); }\n";
    const GLuint vs = glCreateShader(GL_VERTEX_SHADER), fs = glCreateShader(GL_FRAGMENT_SHADER), p = glCreateProgram();
    glShaderSource(vs, 1, &kVertex, NULL);
    glShaderSource(fs, 1, &kFragment, NULL);
    glCompileShader(vs);
    glCompileShader(fs);
    glAttachShader(p, vs);
    glAttachShader(p, fs);
    glLinkProgram(p);
    glDeleteShader(vs);
    glDeleteShader(fs);
    return p;
}

/* One level as RGBA bytes; the texture is bound to `bind` on unit 0. */
static int read_level(GLuint tex, GLenum bind, GLenum face, GLint level, GLint w, GLint h, uint8_t *out)
{
    glBindFramebuffer(GL_FRAMEBUFFER, g_read_fbo);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, face, tex, level);
    if (glCheckFramebufferStatus(GL_FRAMEBUFFER) == GL_FRAMEBUFFER_COMPLETE) {
        glReadPixels(0, 0, w, h, GL_RGBA, GL_UNSIGNED_BYTE, out);
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, face, 0, 0);
        return glGetError() == GL_NO_ERROR ? 0 : -1;
    }
    no_errors();
    if (bind != GL_TEXTURE_2D) return -1;
    /* Not one to draw into (alpha, luminance, compressed): drawn from instead. */
    GLint min, base, most;
    glGetTexParameteriv(bind, GL_TEXTURE_MIN_FILTER, &min);
    glGetTexParameteriv(bind, GL_TEXTURE_BASE_LEVEL, &base);
    glGetTexParameteriv(bind, GL_TEXTURE_MAX_LEVEL, &most);
    glTexParameteri(bind, GL_TEXTURE_MIN_FILTER, GL_NEAREST);
    glTexParameteri(bind, GL_TEXTURE_BASE_LEVEL, level);
    glTexParameteri(bind, GL_TEXTURE_MAX_LEVEL, level);
    glActiveTexture(GL_TEXTURE1);
    glBindTexture(GL_TEXTURE_2D, g_draw_tex);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, w, h, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
    glActiveTexture(GL_TEXTURE0);
    glBindFramebuffer(GL_FRAMEBUFFER, g_draw_fbo);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, g_draw_tex, 0);
    glViewport(0, 0, w, h);
    glUseProgram(g_draw_prog);
    glDrawArrays(GL_TRIANGLES, 0, 3);
    glReadPixels(0, 0, w, h, GL_RGBA, GL_UNSIGNED_BYTE, out);
    glTexParameteri(bind, GL_TEXTURE_MIN_FILTER, min);
    glTexParameteri(bind, GL_TEXTURE_BASE_LEVEL, base);
    glTexParameteri(bind, GL_TEXTURE_MAX_LEVEL, most);
    return glGetError() == GL_NO_ERROR ? 0 : -1;
}

/* The format to make the texture with again, its later glTexSubImage2D calls included. */
static GLenum base_format(GLenum face, GLint level, GLint internal)
{
    GLint alpha = 0, depth = 0;
    switch (internal) {
    case GL_ALPHA: case GL_LUMINANCE: case GL_LUMINANCE_ALPHA: case GL_RGB: case GL_RGBA: case GL_BGRA_EXT:
        return (GLenum)internal;
    default:
        glGetTexLevelParameteriv(face, level, GL_TEXTURE_ALPHA_SIZE, &alpha);
        glGetTexLevelParameteriv(face, level, GL_TEXTURE_DEPTH_SIZE, &depth);
        return depth ? GL_DEPTH_COMPONENT : alpha ? GL_RGBA : GL_RGB;
    }
}

/* RGBA bytes as the format's, in place; bytes a pixel. */
static size_t to_format(uint8_t *px, size_t pixels, GLenum format)
{
    uint8_t *out = px;
    size_t i;
    switch (format) {
    case GL_ALPHA: for (i = 0; i < pixels; ++i) out[i] = px[4 * i + 3]; return 1;
    case GL_LUMINANCE: for (i = 0; i < pixels; ++i) out[i] = px[4 * i]; return 1;
    case GL_LUMINANCE_ALPHA:
        for (i = 0; i < pixels; ++i) { const uint8_t l = px[4 * i], a = px[4 * i + 3]; out[2 * i] = l; out[2 * i + 1] = a; }
        return 2;
    case GL_RGB: for (i = 0; i < pixels; ++i) memmove(out + 3 * i, px + 4 * i, 3); return 3;
    case GL_BGRA_EXT:
        for (i = 0; i < pixels; ++i) { const uint8_t r = px[4 * i]; px[4 * i] = px[4 * i + 2]; px[4 * i + 2] = r; }
        return 4;
    default: return 4;
    }
}

static const GLenum kFaces2D[1] = { GL_TEXTURE_2D };
static const GLenum kFacesCube[6] = {
    GL_TEXTURE_CUBE_MAP_POSITIVE_X, GL_TEXTURE_CUBE_MAP_NEGATIVE_X, GL_TEXTURE_CUBE_MAP_POSITIVE_Y,
    GL_TEXTURE_CUBE_MAP_NEGATIVE_Y, GL_TEXTURE_CUBE_MAP_POSITIVE_Z, GL_TEXTURE_CUBE_MAP_NEGATIVE_Z,
};
static const GLenum kTexParams[4] = { GL_TEXTURE_MIN_FILTER, GL_TEXTURE_MAG_FILTER, GL_TEXTURE_WRAP_S, GL_TEXTURE_WRAP_T };

/* target (0: a name not used yet), parameters, then the levels, ended by a format of 0. */
static int save_texture(gzFile f, GLuint tex)
{
    if (!glIsTexture(tex)) return put_int(f, 0);
    no_errors();
    GLenum bind = GL_TEXTURE_2D;
    glBindTexture(bind, tex);
    if (glGetError() != GL_NO_ERROR) {
        bind = GL_TEXTURE_CUBE_MAP;
        glBindTexture(bind, tex);
        if (glGetError() != GL_NO_ERROR) return fail("texture %u is neither 2D nor a cube", tex);
    }
    const GLenum *faces = bind == GL_TEXTURE_2D ? kFaces2D : kFacesCube;
    const int n_faces = bind == GL_TEXTURE_2D ? 1 : 6;
    if (put_int(f, (GLint)bind)) return -1;
    for (int i = 0; i < 4; ++i) {
        GLint v = 0;
        glGetTexParameteriv(bind, kTexParams[i], &v);
        if (put_int(f, v)) return -1;
    }
    for (int face = 0; face < n_faces; ++face) {
        for (GLint level = 0; level < MAX_LEVELS; ++level) {
            GLint w = 0, h = 0, internal = 0;
            glGetTexLevelParameteriv(faces[face], level, GL_TEXTURE_WIDTH, &w);
            glGetTexLevelParameteriv(faces[face], level, GL_TEXTURE_HEIGHT, &h);
            glGetTexLevelParameteriv(faces[face], level, GL_TEXTURE_INTERNAL_FORMAT, &internal);
            if (glGetError() != GL_NO_ERROR || w <= 0 || h <= 0) break;
            const GLenum format = base_format(faces[face], level, internal);
            const size_t pixels = (size_t)w * (size_t)h;
            uint8_t *px = (uint8_t *)calloc(pixels, 4);
            if (!px) return fail("no memory for texture %u", tex);
            int known = format != GL_DEPTH_COMPONENT && read_level(tex, bind, faces[face], level, w, h, px) == 0;
            if (!known && format != GL_DEPTH_COMPONENT)
                fprintf(stderr, "nbt-sim-gpu: texture %u level %d (0x%x) cannot be read back\n", tex, level, internal);
            no_errors();
            glBindTexture(bind, tex);
            const size_t bytes = known ? pixels * to_format(px, pixels, format) : 0;
            const GLint head[6] = { (GLint)format, (GLint)faces[face], level, w, h, (GLint)bytes };
            const int rc = glsnap_put(f, head, sizeof head) || glsnap_put(f, px, bytes);
            free(px);
            if (rc) return -1;
        }
        no_errors();
    }
    const GLint end[6] = { 0 };
    return glsnap_put(f, end, sizeof end);
}

static int load_texture(gzFile f, GLuint tex)
{
    GLint bind, param[4], head[6];
    if (glsnap_get(f, &bind, sizeof bind)) return -1;
    if (bind == 0) return 0;
    if (glsnap_get(f, param, sizeof param)) return -1;
    glBindTexture((GLenum)bind, tex);
    glPixelStorei(GL_UNPACK_ALIGNMENT, 1);
    for (int i = 0; i < 4; ++i) glTexParameteri((GLenum)bind, kTexParams[i], param[i]);
    for (;;) {
        if (glsnap_get(f, head, sizeof head)) return -1;
        if (head[0] == 0) break;
        if (head[5] < 0 || head[3] <= 0 || head[3] > 16384 || head[4] <= 0 || head[4] > 16384) return fail("texture %u is damaged", tex);
        uint8_t *px = (uint8_t *)malloc((size_t)head[5] + 1);
        if (!px || glsnap_get(f, px, (size_t)head[5])) { free(px); return -1; }
        const int depth = head[0] == GL_DEPTH_COMPONENT;
        glTexImage2D((GLenum)head[1], head[2], head[0], head[3], head[4], 0, (GLenum)head[0],
                     depth ? GL_UNSIGNED_INT : GL_UNSIGNED_BYTE, head[5] ? px : NULL);
        free(px);
    }
    return glGetError() == GL_NO_ERROR ? 0 : fail("texture %u cannot be made", tex);
}

/* --- buffers and renderbuffers --- */

static int save_buffer(gzFile f, GLuint buffer)
{
    GLint size = 0, usage = 0;
    if (!glIsBuffer(buffer)) return put_int(f, -1);
    glBindBuffer(GL_COPY_READ_BUFFER, buffer);
    glGetBufferParameteriv(GL_COPY_READ_BUFFER, GL_BUFFER_SIZE, &size);
    glGetBufferParameteriv(GL_COPY_READ_BUFFER, GL_BUFFER_USAGE, &usage);
    if (put_int(f, size) || put_int(f, usage)) return -1;
    if (size == 0) return 0;
    const void *data = glMapBufferRange(GL_COPY_READ_BUFFER, 0, size, GL_MAP_READ_BIT);
    if (!data) return fail("buffer %u cannot be read back", buffer);
    const int rc = glsnap_put(f, data, (size_t)size);
    glUnmapBuffer(GL_COPY_READ_BUFFER);
    return rc;
}

static int load_buffer(gzFile f, GLuint buffer)
{
    GLint size, usage;
    if (glsnap_get(f, &size, sizeof size)) return -1;
    if (size < 0) return 0;
    if (glsnap_get(f, &usage, sizeof usage)) return -1;
    void *data = malloc((size_t)size + 1);
    if (!data || glsnap_get(f, data, (size_t)size)) { free(data); return -1; }
    glBindBuffer(GL_COPY_READ_BUFFER, buffer);
    if (size) glBufferData(GL_COPY_READ_BUFFER, size, data, (GLenum)usage);
    free(data);
    return glGetError() == GL_NO_ERROR ? 0 : fail("buffer %u cannot be made", buffer);
}

/* Their pixels (depth, stencil) are not kept: a frame begins by clearing them. */
static int save_renderbuffer(gzFile f, GLuint rb)
{
    GLint v[3] = { 0, 0, 0 };
    if (glIsRenderbuffer(rb)) {
        glBindRenderbuffer(GL_RENDERBUFFER, rb);
        glGetRenderbufferParameteriv(GL_RENDERBUFFER, GL_RENDERBUFFER_WIDTH, &v[0]);
        glGetRenderbufferParameteriv(GL_RENDERBUFFER, GL_RENDERBUFFER_HEIGHT, &v[1]);
        glGetRenderbufferParameteriv(GL_RENDERBUFFER, GL_RENDERBUFFER_INTERNAL_FORMAT, &v[2]);
    }
    return glsnap_put(f, v, sizeof v);
}

static int load_renderbuffer(gzFile f, GLuint rb)
{
    GLint v[3];
    if (glsnap_get(f, v, sizeof v)) return -1;
    if (v[0] == 0) return 0;
    glBindRenderbuffer(GL_RENDERBUFFER, rb);
    glRenderbufferStorage(GL_RENDERBUFFER, (GLenum)v[2], v[0], v[1]);
    return glGetError() == GL_NO_ERROR ? 0 : fail("renderbuffer %u cannot be made", rb);
}

/* --- shaders and programs --- */

struct Linked {
    int n;
    GLenum type[MAX_SHADERS];
    char *source[MAX_SHADERS];
};
static struct Linked *g_linked; /* by program name */
static GLuint g_linked_cap;

static char *shader_source(GLuint shader)
{
    GLint n = 0;
    glGetShaderiv(shader, GL_SHADER_SOURCE_LENGTH, &n);
    char *s = (char *)calloc(1, (size_t)n + 1);
    if (s && n > 0) glGetShaderSource(shader, n, NULL, s);
    return s;
}

static struct Linked *linked(GLuint program)
{
    if (program >= MAX_NAME) return NULL;
    if (program >= g_linked_cap) {
        const GLuint cap = program * 2 + 64;
        struct Linked *p = (struct Linked *)realloc(g_linked, cap * sizeof *p);
        if (!p) return NULL;
        memset(p + g_linked_cap, 0, (cap - g_linked_cap) * sizeof *p);
        g_linked = p;
        g_linked_cap = cap;
    }
    struct Linked *l = &g_linked[program];
    for (int i = 0; i < l->n; ++i) free(l->source[i]);
    memset(l, 0, sizeof *l);
    return l;
}

void glsnap_linking(GLuint program)
{
    GLuint shader[MAX_SHADERS];
    GLsizei n = 0;
    struct Linked *l;
    if (!glIsProgram(program) || !(l = linked(program))) return;
    glGetAttachedShaders(program, MAX_SHADERS, &n, shader);
    for (GLsizei i = 0; i < n; ++i) {
        GLint type = 0;
        glGetShaderiv(shader[i], GL_SHADER_TYPE, &type);
        l->type[l->n] = (GLenum)type;
        l->source[l->n++] = shader_source(shader[i]);
    }
}

static int put_string(gzFile f, const char *s)
{
    const GLint n = s ? (GLint)strlen(s) : 0;
    return put_int(f, n) || glsnap_put(f, s, (size_t)n) ? -1 : 0;
}

static char *get_string(gzFile f)
{
    GLint n;
    if (get_count(f, 16 << 20, &n)) return NULL;
    char *s = (char *)calloc(1, (size_t)n + 1);
    if (s && glsnap_get(f, s, (size_t)n)) { free(s); return NULL; }
    return s;
}

/* 0: no float kind; else the components of one element, `ints` for int and sampler kinds. */
static int uniform_size(GLenum type, int *ints)
{
    *ints = 0;
    switch (type) {
    case GL_FLOAT: return 1;
    case GL_FLOAT_VEC2: return 2;
    case GL_FLOAT_VEC3: return 3;
    case GL_FLOAT_VEC4: case GL_FLOAT_MAT2: return 4;
    case GL_FLOAT_MAT3: return 9;
    case GL_FLOAT_MAT4: return 16;
    default: break;
    }
    *ints = 1;
    switch (type) {
    case GL_INT_VEC2: case GL_BOOL_VEC2: return 2;
    case GL_INT_VEC3: case GL_BOOL_VEC3: return 3;
    case GL_INT_VEC4: case GL_BOOL_VEC4: return 4;
    default: return 1; /* int, bool, samplers */
    }
}

static void set_uniform(GLint at, GLenum type, const void *v)
{
    const GLfloat *fv = (const GLfloat *)v;
    const GLint *iv = (const GLint *)v;
    int ints;
    const int n = uniform_size(type, &ints);
    if (type == GL_FLOAT_MAT2) glUniformMatrix2fv(at, 1, GL_FALSE, fv);
    else if (type == GL_FLOAT_MAT3) glUniformMatrix3fv(at, 1, GL_FALSE, fv);
    else if (type == GL_FLOAT_MAT4) glUniformMatrix4fv(at, 1, GL_FALSE, fv);
    else if (ints) (n == 1 ? glUniform1iv : n == 2 ? glUniform2iv : n == 3 ? glUniform3iv : glUniform4iv)(at, 1, iv);
    else (n == 1 ? glUniform1fv : n == 2 ? glUniform2fv : n == 3 ? glUniform3fv : glUniform4fv)(at, 1, fv);
}

static int save_program(gzFile f, GLuint program)
{
    GLuint shader[MAX_SHADERS];
    GLsizei n = 0;
    GLint ok = 0, attribs = 0, uniforms = 0, size;
    GLenum type;
    char name[512];
    glGetAttachedShaders(program, MAX_SHADERS, &n, shader);
    if (put_int(f, n) || glsnap_put(f, shader, (size_t)n * sizeof shader[0])) return -1;
    glGetProgramiv(program, GL_LINK_STATUS, &ok);
    const struct Linked *l = program < g_linked_cap ? &g_linked[program] : NULL;
    if (!l || l->n == 0) ok = 0;
    if (put_int(f, ok ? l->n : 0)) return -1;
    if (!ok) return 0;
    for (int i = 0; i < l->n; ++i)
        if (put_int(f, (GLint)l->type[i]) || put_string(f, l->source[i])) return -1;
    glGetProgramiv(program, GL_ACTIVE_ATTRIBUTES, &attribs);
    if (put_int(f, attribs)) return -1;
    for (GLint i = 0; i < attribs; ++i) {
        glGetActiveAttrib(program, (GLuint)i, sizeof name, NULL, &size, &type, name);
        if (put_string(f, name) || put_int(f, glGetAttribLocation(program, name))) return -1;
    }
    glGetProgramiv(program, GL_ACTIVE_UNIFORMS, &uniforms);
    for (GLint i = 0; i < uniforms; ++i) {
        glGetActiveUniform(program, (GLuint)i, sizeof name - 16, NULL, &size, &type, name);
        char *array = strrchr(name, '[');
        if (array && !strcmp(array, "[0]")) *array = 0; else array = NULL;
        for (GLint e = 0; e < size; ++e) {
            char element[540];
            GLint v[16] = { 0 };
            int ints;
            snprintf(element, sizeof element, array ? "%s[%d]" : "%s", name, e);
            const GLint at = glGetUniformLocation(program, element);
            if (at < 0) continue;
            uniform_size(type, &ints);
            if (ints) glGetUniformiv(program, at, v);
            else glGetUniformfv(program, at, (GLfloat *)(void *)v);
            if (put_string(f, element) || put_int(f, at) || put_int(f, (GLint)type) || glsnap_put(f, v, sizeof v)) return -1;
        }
    }
    return put_string(f, "");
}

static int load_program(gzFile f, GLuint program)
{
    GLuint shader[MAX_SHADERS], temporary[MAX_SHADERS];
    GLint n, linked_n, attribs, at, type;
    if (get_count(f, MAX_SHADERS, &n) || glsnap_get(f, shader, (size_t)n * sizeof shader[0]) ||
        get_count(f, MAX_SHADERS, &linked_n)) return -1;
    if (linked_n) {
        struct Linked *l = linked(program);
        if (!l) return fail("no memory");
        for (GLint i = 0; i < linked_n; ++i) {
            char *source;
            if (glsnap_get(f, &type, sizeof type) || !(source = get_string(f))) return -1;
            temporary[i] = glCreateShader((GLenum)type);
            glShaderSource(temporary[i], 1, (const GLchar *const *)&source, NULL);
            glCompileShader(temporary[i]);
            glAttachShader(program, temporary[i]);
            l->type[l->n] = (GLenum)type;
            l->source[l->n++] = source;
        }
        if (get_count(f, 4096, &attribs)) return -1;
        for (GLint i = 0; i < attribs; ++i) {
            char *name = get_string(f);
            if (!name || glsnap_get(f, &at, sizeof at)) { free(name); return -1; }
            if (at >= 0) glBindAttribLocation(program, (GLuint)at, name);
            free(name);
        }
        glLinkProgram(program);
        for (GLint i = 0; i < linked_n; ++i) {
            glDetachShader(program, temporary[i]);
            glDeleteShader(temporary[i]);
        }
        GLint ok = 0;
        glGetProgramiv(program, GL_LINK_STATUS, &ok);
        if (!ok) return fail("program %u does not link", program);
        glUseProgram(program);
        for (;;) {
            GLint v[16];
            char *name = get_string(f);
            if (!name) return -1;
            if (!*name) { free(name); break; }
            if (glsnap_get(f, &at, sizeof at) || glsnap_get(f, &type, sizeof type) || glsnap_get(f, v, sizeof v)) { free(name); return -1; }
            if (glGetUniformLocation(program, name) != at) {
                fail("it was saved with another graphics driver (program %u, %s)", program, name);
                free(name);
                return -1;
            }
            set_uniform(at, (GLenum)type, v);
            free(name);
        }
        glUseProgram(0);
    }
    for (GLint i = 0; i < n; ++i) glAttachShader(program, shader[i]);
    return glGetError() == GL_NO_ERROR ? 0 : fail("program %u cannot be made", program);
}

/* Shaders and programs share their names: kind 0 none, 1 shader, 2 program, for each. */
static int save_programs(gzFile f, const struct GlSnapOwn *own)
{
    GLint last = 0;
    for (GLuint id = 1; id < MAX_NAME; ++id)
        if (id != own->program && (glIsShader(id) || glIsProgram(id))) last = (GLint)id;
    if (put_int(f, last)) return -1;
    for (GLuint id = 1; id <= (GLuint)last; ++id) {
        GLint type = 0, compiled = 0, deleted = 0;
        if (id == own->program || (!glIsShader(id) && !glIsProgram(id))) {
            if (put_int(f, 0)) return -1;
        } else if (glIsShader(id)) {
            glGetShaderiv(id, GL_SHADER_TYPE, &type);
            glGetShaderiv(id, GL_COMPILE_STATUS, &compiled);
            glGetShaderiv(id, GL_DELETE_STATUS, &deleted);
            char *source = shader_source(id);
            const int rc = put_int(f, 1) || put_int(f, type) || put_int(f, compiled) || put_int(f, deleted) || put_string(f, source);
            free(source);
            if (rc) return -1;
        } else {
            glGetProgramiv(id, GL_DELETE_STATUS, &deleted);
            if (put_int(f, 2) || put_int(f, deleted)) return -1;
        }
    }
    for (GLuint id = 1; id <= (GLuint)last; ++id)
        if (id != own->program && glIsProgram(id) && save_program(f, id)) return -1;
    return 0;
}

static int load_programs(gzFile f)
{
    GLint last;
    int rc = 0;
    if (get_count(f, MAX_NAME, &last)) return -1;
    uint8_t *kind = (uint8_t *)calloc(1, (size_t)last + 1); /* 1 shader, 2 program for its name alone, 3 program */
    uint8_t *deleted = (uint8_t *)calloc(1, (size_t)last + 1);
    if (!kind || !deleted) rc = fail("no memory");
    for (GLuint id = 1; rc == 0 && id <= (GLuint)last; ++id) {
        GLint what, type = 0, compiled = 0, gone = 0;
        char *source = NULL;
        if (glsnap_get(f, &what, sizeof what)) rc = -1;
        else if (what == 1 && (glsnap_get(f, &type, sizeof type) || glsnap_get(f, &compiled, sizeof compiled) ||
                               glsnap_get(f, &gone, sizeof gone) || !(source = get_string(f)))) rc = -1;
        else if (what == 2 && glsnap_get(f, &gone, sizeof gone)) rc = -1;
        else if (what) {
            GLuint got = 0;
            do { /* the unused names before it are given back at the end */
                got = what == 1 ? glCreateShader((GLenum)type) : glCreateProgram();
                if (got && got < id) kind[got] = (uint8_t)what, deleted[got] = 1;
            } while (got && got < id);
            if (got != id) rc = fail("the name %u is not free here", id);
            else if (what == 1) {
                glShaderSource(id, 1, (const GLchar *const *)&source, NULL);
                if (compiled) glCompileShader(id);
            }
            kind[id] = (uint8_t)(what == 2 ? 3 : 1);
            deleted[id] = gone != 0;
        }
        free(source);
    }
    for (GLuint id = 1; rc == 0 && id <= (GLuint)last; ++id)
        if (kind[id] == 3) rc = load_program(f, id);
    for (GLuint id = 1; rc == 0 && id <= (GLuint)last; ++id) {
        if (!deleted[id]) continue;
        if (kind[id] == 1) glDeleteShader(id);
        else glDeleteProgram(id);
    }
    free(kind);
    free(deleted);
    return rc;
}

/* --- what the contexts share --- */

typedef int (*FnObject)(gzFile, GLuint);

static int save_kind(gzFile f, const struct Kind *k, GLuint own, FnObject save)
{
    struct Names names = { 0 };
    int rc = names_in_use(k, own, &names) || save_names(f, &names);
    for (size_t i = 0; rc == 0 && i < names.n; ++i) rc = save(f, names.id[i]);
    free(names.id);
    return rc ? -1 : 0;
}

static int load_kind(gzFile f, const struct Kind *k, FnObject load)
{
    struct Names names = { 0 };
    no_errors();
    int rc = load_names(f, k, &names);
    for (size_t i = 0; rc == 0 && i < names.n; ++i) rc = load(f, names.id[i]);
    free(names.id);
    return rc;
}

static int driver_answers(void)
{
    GLint major = 0, minor = 0;
    no_errors();
    glGetIntegerv(GL_MAJOR_VERSION, &major);
    glGetIntegerv(GL_MINOR_VERSION, &minor);
    no_errors();
    return major * 10 + minor >= 31 ? 0 : fail("the PC's driver has no OpenGL ES 3.1");
}

int glsnap_save_shared(gzFile f, const struct GlSnapOwn *own)
{
    if (driver_answers()) return -1;
    /* The programs first: what reads the textures needs a program of its own. */
    if (save_programs(f, own) || save_kind(f, &kBuffer, 0, save_buffer) ||
        save_kind(f, &kRenderbuffer, 0, save_renderbuffer)) return -1;
    struct Names names = { 0 };
    int rc = names_in_use(&kTexture, own->texture, &names) || save_names(f, &names);
    glGenFramebuffers(1, &g_read_fbo);
    glGenFramebuffers(1, &g_draw_fbo);
    glGenTextures(1, &g_draw_tex);
    g_draw_prog = sampling_program();
    glActiveTexture(GL_TEXTURE0);
    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    glDisable(GL_BLEND);
    glDisable(GL_SCISSOR_TEST);
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_CULL_FACE);
    glDisable(GL_DITHER);
    glDisableVertexAttribArray(0);
    glDisableVertexAttribArray(1);
    for (size_t i = 0; rc == 0 && i < names.n; ++i) rc = save_texture(f, names.id[i]);
    free(names.id);
    glBindFramebuffer(GL_FRAMEBUFFER, 0);
    glUseProgram(0);
    glDeleteFramebuffers(1, &g_read_fbo);
    glDeleteFramebuffers(1, &g_draw_fbo);
    glDeleteTextures(1, &g_draw_tex);
    glDeleteProgram(g_draw_prog);
    glEnable(GL_DITHER);
    no_errors();
    return rc ? -1 : 0;
}

int glsnap_load_shared(gzFile f)
{
    if (driver_answers() || load_programs(f) || load_kind(f, &kBuffer, load_buffer) ||
        load_kind(f, &kRenderbuffer, load_renderbuffer) || load_kind(f, &kTexture, load_texture)) return -1;
    glBindBuffer(GL_COPY_READ_BUFFER, 0);
    return 0;
}

/* --- one context: its framebuffers and state --- */

static const GLenum kAttachments[3] = { GL_COLOR_ATTACHMENT0, GL_DEPTH_ATTACHMENT, GL_STENCIL_ATTACHMENT };

static int save_framebuffer(gzFile f, GLuint fbo)
{
    if (!glIsFramebuffer(fbo)) return put_int(f, 0);
    if (put_int(f, 1)) return -1;
    glBindFramebuffer(GL_FRAMEBUFFER, fbo);
    for (int i = 0; i < 3; ++i) {
        GLint v[4] = { 0, 0, 0, 0 }; /* type, name, level, face */
        glGetFramebufferAttachmentParameteriv(GL_FRAMEBUFFER, kAttachments[i], GL_FRAMEBUFFER_ATTACHMENT_OBJECT_TYPE, &v[0]);
        if (v[0] != GL_NONE)
            glGetFramebufferAttachmentParameteriv(GL_FRAMEBUFFER, kAttachments[i], GL_FRAMEBUFFER_ATTACHMENT_OBJECT_NAME, &v[1]);
        if (v[0] == GL_TEXTURE) {
            glGetFramebufferAttachmentParameteriv(GL_FRAMEBUFFER, kAttachments[i], GL_FRAMEBUFFER_ATTACHMENT_TEXTURE_LEVEL, &v[2]);
            glGetFramebufferAttachmentParameteriv(GL_FRAMEBUFFER, kAttachments[i], GL_FRAMEBUFFER_ATTACHMENT_TEXTURE_CUBE_MAP_FACE, &v[3]);
        }
        if (glsnap_put(f, v, sizeof v)) return -1;
    }
    no_errors();
    return 0;
}

static int load_framebuffer(gzFile f, GLuint fbo)
{
    GLint used, v[4];
    if (glsnap_get(f, &used, sizeof used)) return -1;
    if (!used) return 0;
    glBindFramebuffer(GL_FRAMEBUFFER, fbo);
    for (int i = 0; i < 3; ++i) {
        if (glsnap_get(f, v, sizeof v)) return -1;
        /* One whose object was deleted meanwhile stays empty. */
        if (v[0] == GL_TEXTURE && glIsTexture((GLuint)v[1]))
            glFramebufferTexture2D(GL_FRAMEBUFFER, kAttachments[i], v[3] ? (GLenum)v[3] : GL_TEXTURE_2D, (GLuint)v[1], v[2]);
        else if (v[0] == GL_RENDERBUFFER && glIsRenderbuffer((GLuint)v[1]))
            glFramebufferRenderbuffer(GL_FRAMEBUFFER, kAttachments[i], GL_RENDERBUFFER, (GLuint)v[1]);
    }
    return glGetError() == GL_NO_ERROR ? 0 : fail("framebuffer %u cannot be made", fbo);
}

static const GLenum kSwitches[] = {
    GL_BLEND, GL_CULL_FACE, GL_DEPTH_TEST, GL_DITHER, GL_POLYGON_OFFSET_FILL, GL_SAMPLE_ALPHA_TO_COVERAGE,
    GL_SAMPLE_COVERAGE, GL_SCISSOR_TEST, GL_STENCIL_TEST,
};
enum { kSwitchCount = sizeof kSwitches / sizeof kSwitches[0] };

struct State {
    GLint framebuffer, renderbuffer, program, unit, array, elements;
    GLint tex2d[MAX_UNITS], cube[MAX_UNITS];
    GLint on[kSwitchCount];
    GLint blend_eq[2], blend[4];
    GLint viewport[4], scissor[4], mask[4], depth_mask, depth_func, cull, front;
    GLint pack, unpack, mipmap_hint, stencil_clear, coverage_invert;
    GLint stencil[2][7]; /* func, ref, value mask, fail, depth fail, depth pass, write mask */
    GLfloat clear[4], depth_clear, depth_range[2], blend_color[4], line, offset[2], coverage;
    struct {
        GLint on, size, type, normalized, stride, buffer;
        uint64_t offset;
        GLfloat value[4];
    } attrib[MAX_ATTRIBS];
};

static const GLenum kStencil[2][7] = {
    { GL_STENCIL_FUNC, GL_STENCIL_REF, GL_STENCIL_VALUE_MASK, GL_STENCIL_FAIL, GL_STENCIL_PASS_DEPTH_FAIL,
      GL_STENCIL_PASS_DEPTH_PASS, GL_STENCIL_WRITEMASK },
    { GL_STENCIL_BACK_FUNC, GL_STENCIL_BACK_REF, GL_STENCIL_BACK_VALUE_MASK, GL_STENCIL_BACK_FAIL,
      GL_STENCIL_BACK_PASS_DEPTH_FAIL, GL_STENCIL_BACK_PASS_DEPTH_PASS, GL_STENCIL_BACK_WRITEMASK },
};

static int unit_count(void)
{
    GLint n = 0;
    glGetIntegerv(GL_MAX_COMBINED_TEXTURE_IMAGE_UNITS, &n);
    return n < MAX_UNITS ? n : MAX_UNITS;
}

int glsnap_save_context(gzFile f, GLuint own_framebuffer)
{
    struct State s;
    memset(&s, 0, sizeof s);
    no_errors();
    glGetIntegerv(GL_FRAMEBUFFER_BINDING, &s.framebuffer);
    glGetIntegerv(GL_RENDERBUFFER_BINDING, &s.renderbuffer);
    glGetIntegerv(GL_CURRENT_PROGRAM, &s.program);
    glGetIntegerv(GL_ACTIVE_TEXTURE, &s.unit);
    glGetIntegerv(GL_ARRAY_BUFFER_BINDING, &s.array);
    glGetIntegerv(GL_ELEMENT_ARRAY_BUFFER_BINDING, &s.elements);
    for (int i = 0; i < unit_count(); ++i) {
        glActiveTexture(GL_TEXTURE0 + (GLenum)i);
        glGetIntegerv(GL_TEXTURE_BINDING_2D, &s.tex2d[i]);
        glGetIntegerv(GL_TEXTURE_BINDING_CUBE_MAP, &s.cube[i]);
    }
    glActiveTexture((GLenum)s.unit);
    for (int i = 0; i < kSwitchCount; ++i) s.on[i] = glIsEnabled(kSwitches[i]);
    glGetIntegerv(GL_BLEND_EQUATION_RGB, &s.blend_eq[0]);
    glGetIntegerv(GL_BLEND_EQUATION_ALPHA, &s.blend_eq[1]);
    glGetIntegerv(GL_BLEND_SRC_RGB, &s.blend[0]);
    glGetIntegerv(GL_BLEND_DST_RGB, &s.blend[1]);
    glGetIntegerv(GL_BLEND_SRC_ALPHA, &s.blend[2]);
    glGetIntegerv(GL_BLEND_DST_ALPHA, &s.blend[3]);
    glGetIntegerv(GL_VIEWPORT, s.viewport);
    glGetIntegerv(GL_SCISSOR_BOX, s.scissor);
    glGetIntegerv(GL_COLOR_WRITEMASK, s.mask);
    glGetIntegerv(GL_DEPTH_WRITEMASK, &s.depth_mask);
    glGetIntegerv(GL_DEPTH_FUNC, &s.depth_func);
    glGetIntegerv(GL_CULL_FACE_MODE, &s.cull);
    glGetIntegerv(GL_FRONT_FACE, &s.front);
    glGetIntegerv(GL_PACK_ALIGNMENT, &s.pack);
    glGetIntegerv(GL_UNPACK_ALIGNMENT, &s.unpack);
    glGetIntegerv(GL_GENERATE_MIPMAP_HINT, &s.mipmap_hint);
    glGetIntegerv(GL_STENCIL_CLEAR_VALUE, &s.stencil_clear);
    glGetIntegerv(GL_SAMPLE_COVERAGE_INVERT, &s.coverage_invert);
    for (int side = 0; side < 2; ++side)
        for (int i = 0; i < 7; ++i) glGetIntegerv(kStencil[side][i], &s.stencil[side][i]);
    glGetFloatv(GL_COLOR_CLEAR_VALUE, s.clear);
    glGetFloatv(GL_DEPTH_CLEAR_VALUE, &s.depth_clear);
    glGetFloatv(GL_DEPTH_RANGE, s.depth_range);
    glGetFloatv(GL_BLEND_COLOR, s.blend_color);
    glGetFloatv(GL_LINE_WIDTH, &s.line);
    glGetFloatv(GL_POLYGON_OFFSET_FACTOR, &s.offset[0]);
    glGetFloatv(GL_POLYGON_OFFSET_UNITS, &s.offset[1]);
    glGetFloatv(GL_SAMPLE_COVERAGE_VALUE, &s.coverage);
    for (GLuint i = 0; i < MAX_ATTRIBS; ++i) {
        void *at = NULL;
        glGetVertexAttribiv(i, GL_VERTEX_ATTRIB_ARRAY_ENABLED, &s.attrib[i].on);
        glGetVertexAttribiv(i, GL_VERTEX_ATTRIB_ARRAY_SIZE, &s.attrib[i].size);
        glGetVertexAttribiv(i, GL_VERTEX_ATTRIB_ARRAY_TYPE, &s.attrib[i].type);
        glGetVertexAttribiv(i, GL_VERTEX_ATTRIB_ARRAY_NORMALIZED, &s.attrib[i].normalized);
        glGetVertexAttribiv(i, GL_VERTEX_ATTRIB_ARRAY_STRIDE, &s.attrib[i].stride);
        glGetVertexAttribiv(i, GL_VERTEX_ATTRIB_ARRAY_BUFFER_BINDING, &s.attrib[i].buffer);
        glGetVertexAttribPointerv(i, GL_VERTEX_ATTRIB_ARRAY_POINTER, &at);
        s.attrib[i].offset = (uint64_t)(uintptr_t)at;
        glGetVertexAttribfv(i, GL_CURRENT_VERTEX_ATTRIB, s.attrib[i].value);
    }
    no_errors();
    const int rc = save_kind(f, &kFramebuffer, own_framebuffer, save_framebuffer);
    glBindFramebuffer(GL_FRAMEBUFFER, (GLuint)s.framebuffer);
    return rc || glsnap_put(f, &s, sizeof s) ? -1 : 0;
}

int glsnap_load_context(gzFile f)
{
    struct State s;
    if (load_kind(f, &kFramebuffer, load_framebuffer) || glsnap_get(f, &s, sizeof s)) return -1;
    no_errors();
    for (int i = 0; i < unit_count(); ++i) {
        glActiveTexture(GL_TEXTURE0 + (GLenum)i);
        glBindTexture(GL_TEXTURE_2D, (GLuint)s.tex2d[i]);
        glBindTexture(GL_TEXTURE_CUBE_MAP, (GLuint)s.cube[i]);
    }
    glActiveTexture((GLenum)s.unit);
    for (int i = 0; i < kSwitchCount; ++i) (s.on[i] ? glEnable : glDisable)(kSwitches[i]);
    glBlendEquationSeparate((GLenum)s.blend_eq[0], (GLenum)s.blend_eq[1]);
    glBlendFuncSeparate((GLenum)s.blend[0], (GLenum)s.blend[1], (GLenum)s.blend[2], (GLenum)s.blend[3]);
    glViewport(s.viewport[0], s.viewport[1], s.viewport[2], s.viewport[3]);
    glScissor(s.scissor[0], s.scissor[1], s.scissor[2], s.scissor[3]);
    glColorMask(s.mask[0] != 0, s.mask[1] != 0, s.mask[2] != 0, s.mask[3] != 0);
    glDepthMask(s.depth_mask != 0);
    glDepthFunc((GLenum)s.depth_func);
    glCullFace((GLenum)s.cull);
    glFrontFace((GLenum)s.front);
    glPixelStorei(GL_PACK_ALIGNMENT, s.pack);
    glPixelStorei(GL_UNPACK_ALIGNMENT, s.unpack);
    glHint(GL_GENERATE_MIPMAP_HINT, (GLenum)s.mipmap_hint);
    glClearStencil(s.stencil_clear);
    glSampleCoverage(s.coverage, s.coverage_invert != 0);
    for (int side = 0; side < 2; ++side) {
        const GLenum face = side ? GL_BACK : GL_FRONT;
        const GLint *v = s.stencil[side];
        glStencilFuncSeparate(face, (GLenum)v[0], v[1], (GLuint)v[2]);
        glStencilOpSeparate(face, (GLenum)v[3], (GLenum)v[4], (GLenum)v[5]);
        glStencilMaskSeparate(face, (GLuint)v[6]);
    }
    glClearColor(s.clear[0], s.clear[1], s.clear[2], s.clear[3]);
    glClearDepthf(s.depth_clear);
    glDepthRangef(s.depth_range[0], s.depth_range[1]);
    glBlendColor(s.blend_color[0], s.blend_color[1], s.blend_color[2], s.blend_color[3]);
    glLineWidth(s.line);
    glPolygonOffset(s.offset[0], s.offset[1]);
    for (GLuint i = 0; i < MAX_ATTRIBS; ++i) {
        glVertexAttrib4fv(i, s.attrib[i].value);
        /* A client's array comes with each draw (gl_runner.c); only buffers' stay. */
        if (s.attrib[i].buffer && glIsBuffer((GLuint)s.attrib[i].buffer)) {
            glBindBuffer(GL_ARRAY_BUFFER, (GLuint)s.attrib[i].buffer);
            glVertexAttribPointer(i, s.attrib[i].size, (GLenum)s.attrib[i].type, s.attrib[i].normalized != 0, s.attrib[i].stride,
                                  (const void *)(uintptr_t)s.attrib[i].offset);
        }
        (s.attrib[i].on ? glEnableVertexAttribArray : glDisableVertexAttribArray)(i);
    }
    glBindBuffer(GL_ARRAY_BUFFER, (GLuint)s.array);
    glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, (GLuint)s.elements);
    glBindRenderbuffer(GL_RENDERBUFFER, (GLuint)s.renderbuffer);
    glBindFramebuffer(GL_FRAMEBUFFER, (GLuint)s.framebuffer);
    glUseProgram(glIsProgram((GLuint)s.program) ? (GLuint)s.program : 0);
    const GLenum error = glGetError();
    return error == GL_NO_ERROR ? 0 : fail("a context's state is refused (0x%x)", error);
}
