/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room libGLESv2_CM.so for the simulator's NBT target: glClear, and
 * what NBT Manager and the SDK need to show a picture on a unit whose window
 * cannot be locked (their GLES path). As the unit's: no shader compiler
 * (GL_SHADER_COMPILER 0, glGetShaderiv(GL_COMPILE_STATUS) refused), shader
 * binaries in NVIDIA's format 0x890B. One program is known, the one the unit's
 * own ContentShader files make (their GLSL lies beside them): a texture, its
 * rows turned over, times u_ConstAlpha. It is drawn by the CPU, nearest texel,
 * for a rectangle given as a strip of four corners; anything else is refused.
 * Written from the OpenGL ES 2.0 specification.
 */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "sim_kd.h"

enum {
    GL_NO_ERROR = 0, GL_INVALID_ENUM = 0x500, GL_INVALID_VALUE = 0x501, GL_INVALID_OPERATION = 0x502,
    GL_OUT_OF_MEMORY = 0x505, GL_COLOR_BUFFER_BIT = 0x4000, GL_TRIANGLE_STRIP = 5, GL_TEXTURE_2D = 0x0DE1,
    GL_MAX_TEXTURE_SIZE = 0x0D33, GL_UNSIGNED_BYTE = 0x1401, GL_FLOAT = 0x1406, GL_RGBA = 0x1908,
    GL_NEAREST = 0x2600, GL_LINEAR = 0x2601, GL_TEXTURE_MIN_FILTER = 0x2801, GL_TEXTURE_WRAP_S = 0x2802,
    GL_TEXTURE_WRAP_T = 0x2803, GL_CLAMP_TO_EDGE = 0x812F, GL_FRAGMENT_SHADER = 0x8B30,
    GL_VERTEX_SHADER = 0x8B31, GL_COMPILE_STATUS = 0x8B81, GL_LINK_STATUS = 0x8B82, GL_SHADER_COMPILER = 0x8DFA,
    NV_PLATFORM_BINARY = 0x890B, MAX_SIZE = 2048
};
enum { SHADERS = 8, PROGRAMS = 4, TEXTURES = 8, ATTRIBUTES = 2, POSITION = 0, TEXCOORD = 1, MATRIX = 0, SAMPLER, ALPHA };

typedef struct Texture {
    int used, width, height, min_filter, wrap_s, wrap_t;
    uint8_t *rgba;
} Texture;

static unsigned g_error;
static float g_clear[3], g_matrix[16], g_alpha;
static struct { unsigned type; int loaded; } g_shaders[SHADERS];
static struct { int used, linked; unsigned vertex, fragment; } g_programs[PROGRAMS];
static Texture g_textures[TEXTURES];
static unsigned g_program, g_texture; /* 0: none */
static int g_view[4];
static struct { int on, size, stride; const uint8_t *at; } g_attributes[ATTRIBUTES];

/* What a context made is gone with it. */
static void own(void)
{
    static unsigned context;
    const unsigned now = sim_egl_context();
    if (now == context) {
        return;
    }
    context = now;
    for (unsigned i = 0; i < TEXTURES; ++i) {
        free(g_textures[i].rgba);
    }
    memset(g_textures, 0, sizeof(g_textures));
    memset(g_shaders, 0, sizeof(g_shaders));
    memset(g_programs, 0, sizeof(g_programs));
    memset(g_attributes, 0, sizeof(g_attributes));
    g_program = g_texture = g_error = 0;
}

static void error(unsigned code)
{
    if (!g_error) {
        g_error = code;
    }
}

static unsigned byte_of(float v)
{
    return v <= 0 ? 0 : v >= 1 ? 255 : (unsigned)(v * 255.0f + 0.5f);
}

static void put(const SimEglTarget *t, int x, int y, unsigned r, unsigned g, unsigned b)
{
    uint8_t *at = t->pixels + (size_t)y * (size_t)t->pitch + x * t->bytes;
    if (t->bytes == 4) {
        const uint32_t v = 0xff000000u | r << 16 | g << 8 | b;
        memcpy(at, &v, 4);
    } else {
        const uint16_t v = (uint16_t)((r >> 3) << 11 | (g >> 2) << 5 | b >> 3);
        memcpy(at, &v, 2);
    }
}

unsigned glGetError(void)
{
    own();
    const unsigned code = g_error;
    g_error = GL_NO_ERROR;
    return code;
}

void glGetIntegerv(unsigned name, int *value)
{
    switch (name) {
    case GL_SHADER_COMPILER: *value = 0; break;
    case GL_MAX_TEXTURE_SIZE: *value = MAX_SIZE; break;
    default: error(GL_INVALID_ENUM);
    }
}

void glClearColor(float red, float green, float blue, float alpha)
{
    (void)alpha;
    g_clear[0] = red;
    g_clear[1] = green;
    g_clear[2] = blue;
}

void glClear(unsigned mask)
{
    SimEglTarget t;
    if (!(mask & GL_COLOR_BUFFER_BIT) || !sim_egl_target(&t)) {
        return;
    }
    const unsigned r = byte_of(g_clear[0]), g = byte_of(g_clear[1]), b = byte_of(g_clear[2]);
    for (int y = 0; y < t.height; ++y) {
        for (int x = 0; x < t.width; ++x) {
            put(&t, x, y, r, g, b);
        }
    }
}

void glFinish(void)
{
}

unsigned glCreateShader(unsigned type)
{
    own();
    if (type != GL_VERTEX_SHADER && type != GL_FRAGMENT_SHADER) {
        error(GL_INVALID_ENUM);
        return 0;
    }
    for (unsigned i = 0; i < SHADERS; ++i) {
        if (!g_shaders[i].type) {
            g_shaders[i].type = type;
            g_shaders[i].loaded = 0;
            return i + 1;
        }
    }
    error(GL_OUT_OF_MEMORY);
    return 0;
}

void glShaderBinary(int count, const unsigned *shaders, unsigned format, const void *binary, int length)
{
    if (format != NV_PLATFORM_BINARY) {
        error(GL_INVALID_ENUM);
        return;
    }
    if (count != 1 || !binary || length <= 0 || !shaders[0] || shaders[0] > SHADERS || sim_kd_fault("shader")) {
        error(GL_INVALID_VALUE);
        return;
    }
    g_shaders[shaders[0] - 1].loaded = 1;
}

void glGetShaderiv(unsigned shader, unsigned name, int *value)
{
    (void)shader;
    (void)value;
    error(name == GL_COMPILE_STATUS ? GL_INVALID_OPERATION : GL_INVALID_ENUM); /* no compiler */
}

unsigned glCreateProgram(void)
{
    own();
    for (unsigned i = 0; i < PROGRAMS; ++i) {
        if (!g_programs[i].used) {
            memset(&g_programs[i], 0, sizeof(g_programs[i]));
            g_programs[i].used = 1;
            return i + 1;
        }
    }
    error(GL_OUT_OF_MEMORY);
    return 0;
}

static int program_ok(unsigned program)
{
    if (!program || program > PROGRAMS || !g_programs[program - 1].used) {
        error(GL_INVALID_VALUE);
        return 0;
    }
    return 1;
}

void glAttachShader(unsigned program, unsigned shader)
{
    if (!program_ok(program) || !shader || shader > SHADERS || !g_shaders[shader - 1].type) {
        error(GL_INVALID_VALUE);
        return;
    }
    unsigned *stage = g_shaders[shader - 1].type == GL_VERTEX_SHADER ? &g_programs[program - 1].vertex
                                                                   : &g_programs[program - 1].fragment;
    if (*stage) {
        error(GL_INVALID_OPERATION);
        return;
    }
    *stage = shader;
}

void glLinkProgram(unsigned program)
{
    if (program_ok(program)) {
        const unsigned v = g_programs[program - 1].vertex, f = g_programs[program - 1].fragment;
        g_programs[program - 1].linked = v && f && g_shaders[v - 1].loaded && g_shaders[f - 1].loaded && !sim_kd_fault("link");
    }
}

void glGetProgramiv(unsigned program, unsigned name, int *value)
{
    if (name != GL_LINK_STATUS) {
        error(GL_INVALID_ENUM);
    } else if (program_ok(program)) {
        *value = g_programs[program - 1].linked;
    }
}

void glGetProgramInfoLog(unsigned program, int size, int *length, char *log)
{
    (void)program;
    if (size > 0) {
        log[0] = 0;
    }
    if (length) {
        *length = 0;
    }
}

static int linked(unsigned program)
{
    if (!program_ok(program)) {
        return 0;
    }
    if (!g_programs[program - 1].linked) {
        error(GL_INVALID_OPERATION);
        return 0;
    }
    return 1;
}

void glUseProgram(unsigned program)
{
    if (linked(program)) {
        g_program = program;
    }
}

int glGetAttribLocation(unsigned program, const char *name)
{
    return !linked(program) ? -1 : !strcmp(name, "a_Position") ? POSITION : !strcmp(name, "a_TextureCoordinate") ? TEXCOORD : -1;
}

int glGetUniformLocation(unsigned program, const char *name)
{
    return !linked(program) ? -1 : !strcmp(name, "u_MVPMatrix") ? MATRIX : !strcmp(name, "tex0") ? SAMPLER
         : !strcmp(name, "u_ConstAlpha") ? ALPHA : -1;
}

static int uniform(int location, int wanted)
{
    if (!g_program || location != wanted) {
        error(GL_INVALID_OPERATION);
        return 0;
    }
    return 1;
}

void glUniform1i(int location, int value)
{
    if (uniform(location, SAMPLER) && value != 0) {
        error(GL_INVALID_VALUE); /* one texture unit is kept here */
    }
}

void glUniform1f(int location, float value)
{
    if (uniform(location, ALPHA)) {
        g_alpha = value;
    }
}

void glUniformMatrix4fv(int location, int count, unsigned char transpose, const float *value)
{
    if (count != 1 || transpose) {
        error(GL_INVALID_VALUE);
    } else if (uniform(location, MATRIX)) {
        memcpy(g_matrix, value, sizeof(g_matrix));
    }
}

void glGenTextures(int count, unsigned *textures)
{
    own();
    for (unsigned i = 0; i < TEXTURES && count > 0; ++i) {
        if (!g_textures[i].used) {
            memset(&g_textures[i], 0, sizeof(g_textures[i]));
            g_textures[i].used = 1;
            *textures++ = i + 1;
            --count;
        }
    }
    if (count > 0) {
        error(GL_OUT_OF_MEMORY);
    }
}

void glBindTexture(unsigned target, unsigned texture)
{
    if (target != GL_TEXTURE_2D) {
        error(GL_INVALID_ENUM);
    } else if (texture > TEXTURES) {
        error(GL_INVALID_VALUE);
    } else {
        g_texture = texture;
    }
}

static Texture *bound(unsigned target)
{
    if (target != GL_TEXTURE_2D) {
        error(GL_INVALID_ENUM);
        return NULL;
    }
    if (!g_texture) {
        error(GL_INVALID_OPERATION);
        return NULL;
    }
    return &g_textures[g_texture - 1];
}

void glTexParameteri(unsigned target, unsigned name, int value)
{
    Texture *t = bound(target);
    if (!t) {
        return;
    }
    if (name == GL_TEXTURE_MIN_FILTER) {
        t->min_filter = value;
    } else if (name == GL_TEXTURE_WRAP_S) {
        t->wrap_s = value;
    } else if (name == GL_TEXTURE_WRAP_T) {
        t->wrap_t = value;
    }
}

void glTexImage2D(unsigned target, int level, int internal, int width, int height, int border, unsigned format,
                  unsigned type, const void *pixels)
{
    Texture *t = bound(target);
    if (!t) {
        return;
    }
    if (internal != GL_RGBA || format != GL_RGBA || type != GL_UNSIGNED_BYTE) {
        error(GL_INVALID_ENUM); /* the one format the callers use */
        return;
    }
    if (level || border || width <= 0 || height <= 0 || width > MAX_SIZE || height > MAX_SIZE) {
        error(GL_INVALID_VALUE);
        return;
    }
    const size_t bytes = (size_t)width * (size_t)height * 4u;
    uint8_t *rgba = (uint8_t *)calloc(1, bytes);
    if (!rgba) {
        error(GL_OUT_OF_MEMORY);
        return;
    }
    if (pixels) {
        memcpy(rgba, pixels, bytes);
    }
    free(t->rgba);
    t->rgba = rgba;
    t->width = width;
    t->height = height;
}

void glTexSubImage2D(unsigned target, int level, int x, int y, int width, int height, unsigned format, unsigned type,
                     const void *pixels)
{
    Texture *t = bound(target);
    if (!t) {
        return;
    }
    if (format != GL_RGBA || type != GL_UNSIGNED_BYTE) {
        error(GL_INVALID_ENUM);
    } else if (!t->rgba) {
        error(GL_INVALID_OPERATION);
    } else if (level || x < 0 || y < 0 || width < 0 || height < 0 || x + width > t->width || y + height > t->height) {
        error(GL_INVALID_VALUE);
    } else {
        for (int row = 0; row < height; ++row) {
            memcpy(t->rgba + ((size_t)(y + row) * (size_t)t->width + (size_t)x) * 4u,
                   (const uint8_t *)pixels + (size_t)row * (size_t)width * 4u, (size_t)width * 4u);
        }
    }
}

void glViewport(int x, int y, int width, int height)
{
    if (width < 0 || height < 0) {
        error(GL_INVALID_VALUE);
        return;
    }
    g_view[0] = x;
    g_view[1] = y;
    g_view[2] = width;
    g_view[3] = height;
}

void glEnableVertexAttribArray(unsigned index)
{
    if (index < ATTRIBUTES) {
        g_attributes[index].on = 1;
    } else {
        error(GL_INVALID_VALUE);
    }
}

void glVertexAttribPointer(unsigned index, int size, unsigned type, unsigned char normalized, int stride, const void *at)
{
    (void)normalized;
    if (index >= ATTRIBUTES || size < 2 || size > 4 || type != GL_FLOAT || stride < 0) {
        error(GL_INVALID_VALUE);
        return;
    }
    g_attributes[index].size = size;
    g_attributes[index].stride = stride ? stride : size * 4;
    g_attributes[index].at = (const uint8_t *)at;
}

/* The corner's place in the surface (x, y from its top left) and in the texture. */
static void corner(const SimEglTarget *t, int i, float out[4])
{
    float in[4] = {0, 0, 0, 1}, clip[4], uv[2];
    memcpy(in, g_attributes[POSITION].at + i * g_attributes[POSITION].stride, (size_t)g_attributes[POSITION].size * 4u);
    memcpy(uv, g_attributes[TEXCOORD].at + i * g_attributes[TEXCOORD].stride, 8);
    for (int row = 0; row < 4; ++row) {
        clip[row] = 0;
        for (int column = 0; column < 4; ++column) {
            clip[row] += g_matrix[column * 4 + row] * in[column];
        }
    }
    const float w = clip[3] != 0 ? clip[3] : 1;
    out[0] = (float)g_view[0] + (clip[0] / w + 1) * 0.5f * (float)g_view[2];
    out[1] = (float)t->height - ((float)g_view[1] + (clip[1] / w + 1) * 0.5f * (float)g_view[3]);
    out[2] = uv[0];
    out[3] = 1 - uv[1]; /* ContentShader_vertex turns the rows over */
}

void glDrawArrays(unsigned mode, int first, int count)
{
    SimEglTarget target;
    if (mode != GL_TRIANGLE_STRIP || first || count != 4) {
        error(GL_INVALID_ENUM);
        return;
    }
    if (!g_program || !g_attributes[POSITION].on || !g_attributes[TEXCOORD].on || sim_kd_fault("draw")) {
        error(GL_INVALID_OPERATION);
        return;
    }
    if (!sim_egl_target(&target)) {
        return;
    }
    float c[4][4];
    for (int i = 0; i < 4; ++i) {
        corner(&target, i, c[i]);
    }
    /* Corners 0 and 1 share a side, 0 and 2 the other. */
    if (c[0][0] != c[1][0] || c[2][0] != c[3][0] || c[0][1] != c[2][1] || c[1][1] != c[3][1] || c[0][0] == c[2][0] ||
        c[0][1] == c[1][1]) {
        error(GL_INVALID_OPERATION); /* no upright rectangle */
        return;
    }
    const Texture *t = g_texture ? &g_textures[g_texture - 1] : NULL;
    /* A size that is no power of two needs clamping and no mipmaps, else it samples black. */
    const int pot = t && !(t->width & (t->width - 1)) && !(t->height & (t->height - 1));
    const int complete = t && t->rgba && (t->min_filter == GL_NEAREST || t->min_filter == GL_LINEAR) &&
                         (pot || (t->wrap_s == GL_CLAMP_TO_EDGE && t->wrap_t == GL_CLAMP_TO_EDGE));
    const unsigned alpha = byte_of(g_alpha);
    for (int y = 0; y < target.height; ++y) {
        const float down = ((float)y + 0.5f - c[0][1]) / (c[1][1] - c[0][1]);
        if (down < 0 || down >= 1) {
            continue;
        }
        const float v = c[0][3] + down * (c[1][3] - c[0][3]);
        for (int x = 0; x < target.width; ++x) {
            const float across = ((float)x + 0.5f - c[0][0]) / (c[2][0] - c[0][0]);
            if (across < 0 || across >= 1) {
                continue;
            }
            uint8_t rgb[3] = {0, 0, 0};
            if (complete) {
                int tx = (int)((c[0][2] + across * (c[2][2] - c[0][2])) * (float)t->width), ty = (int)(v * (float)t->height);
                tx = tx < 0 ? 0 : tx >= t->width ? t->width - 1 : tx;
                ty = ty < 0 ? 0 : ty >= t->height ? t->height - 1 : ty;
                memcpy(rgb, t->rgba + ((size_t)ty * (size_t)t->width + (size_t)tx) * 4u, 3);
            }
            put(&target, x, y, rgb[0] * alpha / 255, rgb[1] * alpha / 255, rgb[2] * alpha / 255);
        }
    }
}
