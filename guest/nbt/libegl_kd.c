/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room libEGL.so for the simulator's original NBT target: EGL 1.4 window
 * surfaces on KD windows (libkd.c), written by the CPU through
 * EGL_KHR_lock_surface and shown by eglSwapBuffers on the simulator's
 * compositor. No GL: the unit's GLES 2 compiles no shader, so the manager and
 * applications draw on the CPU; only glClear is served (libgles_cm.c).
 * Which configs exist, and steps that refuse or hang for a test: sim_kd.h.
 */
#include <devctl.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "sim_gpu_proto.h"
#include "sim_kd.h"

typedef int32_t EGLint;
typedef unsigned EGLBoolean;
typedef unsigned EGLenum;
typedef void *EGLDisplay;
typedef void *EGLConfig;
typedef void *EGLContext;
typedef void *EGLSurface;

enum {
    EGL_SUCCESS = 0x3000, EGL_NOT_INITIALIZED = 0x3001, EGL_BAD_ACCESS = 0x3002,
    EGL_BAD_ALLOC = 0x3003, EGL_BAD_ATTRIBUTE = 0x3004, EGL_BAD_CONFIG = 0x3005,
    EGL_BAD_CONTEXT = 0x3006, EGL_BAD_DISPLAY = 0x3008, EGL_BAD_MATCH = 0x3009,
    EGL_BAD_NATIVE_WINDOW = 0x300B, EGL_BAD_PARAMETER = 0x300C, EGL_BAD_SURFACE = 0x300D,
    EGL_BUFFER_SIZE = 0x3020, EGL_ALPHA_SIZE = 0x3021, EGL_BLUE_SIZE = 0x3022,
    EGL_GREEN_SIZE = 0x3023, EGL_RED_SIZE = 0x3024, EGL_DEPTH_SIZE = 0x3025,
    EGL_STENCIL_SIZE = 0x3026, EGL_CONFIG_CAVEAT = 0x3027, EGL_CONFIG_ID = 0x3028,
    EGL_LEVEL = 0x3029, EGL_NATIVE_RENDERABLE = 0x302D, EGL_NATIVE_VISUAL_ID = 0x302E,
    EGL_NATIVE_VISUAL_TYPE = 0x302F, EGL_SAMPLES = 0x3031, EGL_SAMPLE_BUFFERS = 0x3032,
    EGL_SURFACE_TYPE = 0x3033, EGL_TRANSPARENT_TYPE = 0x3034, EGL_NONE = 0x3038,
    EGL_RENDERABLE_TYPE = 0x3040, EGL_CONFORMANT = 0x3042, EGL_MATCH_FORMAT_KHR = 0x3043,
    EGL_VENDOR = 0x3053, EGL_VERSION = 0x3054, EGL_EXTENSIONS = 0x3055, EGL_HEIGHT = 0x3056,
    EGL_WIDTH = 0x3057, EGL_CLIENT_APIS = 0x308D, EGL_OPENGL_ES_API = 0x30A0,
    EGL_FORMAT_RGB_565_EXACT_KHR = 0x30C0, EGL_FORMAT_RGBA_8888_EXACT_KHR = 0x30C2,
    EGL_BITMAP_POINTER_KHR = 0x30C6, EGL_BITMAP_PITCH_KHR = 0x30C7, EGL_BITMAP_ORIGIN_KHR = 0x30C8,
    EGL_BITMAP_PIXEL_RED_OFFSET_KHR = 0x30C9, EGL_BITMAP_PIXEL_GREEN_OFFSET_KHR = 0x30CA,
    EGL_BITMAP_PIXEL_BLUE_OFFSET_KHR = 0x30CB, EGL_BITMAP_PIXEL_ALPHA_OFFSET_KHR = 0x30CC,
    EGL_UPPER_LEFT_KHR = 0x30CF,
    EGL_WINDOW_BIT = 0x0004, EGL_LOCK_SURFACE_BIT_KHR = 0x0080, EGL_OPENGL_ES2_BIT = 0x0004
};

typedef struct Config {
    EGLint id, red, green, blue, alpha, buffer;
    int lockable, es2;
} Config;

#define SURFACE_MAGIC 0x45475331u /* "EGS1" */
typedef struct Surface {
    uint32_t magic;
    const Config *config;
    SimKdWindow *window;
    uint8_t *bitmap; /* the config's pixels, top row first */
    int pitch;
    int locked;
} Surface;

#define CONTEXT_MAGIC 0x45474331u /* "EGC1" */
typedef struct Context {
    uint32_t magic;
} Context;

static int g_display_token;
static int g_initialized;
static EGLint g_error = EGL_SUCCESS;
static Config g_configs[8];
static int g_config_count;
static Surface *g_draw;
static Context *g_current;

static EGLBoolean fail(EGLint error)
{
    g_error = error;
    return 0;
}

static EGLBoolean ok(void)
{
    g_error = EGL_SUCCESS;
    return 1;
}

/* "565lg,8888l": each a config (sim_kd.h). */
static void load_configs(void)
{
    char text[96];
    if (!sim_kd_conf("configs", text, sizeof(text))) {
        snprintf(text, sizeof(text), "565lg,8888l");
    }
    g_config_count = 0;
    for (char *token = strtok(text, ","); token && g_config_count < 8; token = strtok(NULL, ",")) {
        Config c;
        memset(&c, 0, sizeof(c));
        size_t digits = strspn(token, "0123456789");
        if (digits == 3 && !strncmp(token, "565", 3)) {
            c.red = 5; c.green = 6; c.blue = 5; c.alpha = 0; c.buffer = 16;
        } else if (digits == 4 && !strncmp(token, "8888", 4)) {
            c.red = c.green = c.blue = c.alpha = 8; c.buffer = 32;
        } else if (digits == 4 && !strncmp(token, "8880", 4)) {
            c.red = c.green = c.blue = 8; c.alpha = 0; c.buffer = 32;
        } else {
            continue;
        }
        c.lockable = strchr(token + digits, 'l') != NULL;
        c.es2 = strchr(token + digits, 'g') != NULL;
        c.id = g_config_count + 1;
        g_configs[g_config_count++] = c;
    }
}

static const Config *config_of(EGLConfig handle)
{
    const Config *c = (const Config *)handle;
    return c >= g_configs && c < g_configs + g_config_count ? c : NULL;
}

static Surface *surface_of(EGLSurface handle)
{
    Surface *s = (Surface *)handle;
    return s && s->magic == SURFACE_MAGIC ? s : NULL;
}

static int display_ok(EGLDisplay display)
{
    if (display != &g_display_token) {
        g_error = EGL_BAD_DISPLAY;
        return 0;
    }
    if (!g_initialized) {
        g_error = EGL_NOT_INITIALIZED;
        return 0;
    }
    return 1;
}

EGLint eglGetError(void)
{
    EGLint error = g_error;
    g_error = EGL_SUCCESS;
    return error;
}

EGLDisplay eglGetDisplay(void *native)
{
    (void)native;
    return &g_display_token;
}

EGLBoolean eglInitialize(EGLDisplay display, EGLint *major, EGLint *minor)
{
    if (display != &g_display_token) {
        return fail(EGL_BAD_DISPLAY);
    }
    if (sim_kd_fault("eglinit")) {
        return fail(EGL_NOT_INITIALIZED);
    }
    load_configs();
    g_initialized = 1;
    if (major) {
        *major = 1;
    }
    if (minor) {
        *minor = 4;
    }
    return ok();
}

EGLBoolean eglTerminate(EGLDisplay display)
{
    if (display != &g_display_token) {
        return fail(EGL_BAD_DISPLAY);
    }
    g_initialized = 0;
    g_draw = NULL;
    g_current = NULL;
    return ok();
}

const char *eglQueryString(EGLDisplay display, EGLint name)
{
    if (!display_ok(display)) {
        return NULL;
    }
    g_error = EGL_SUCCESS;
    switch (name) {
    case EGL_VENDOR: return "NBTFoundry simulator";
    case EGL_VERSION: return "1.4 nbt-sim";
    case EGL_CLIENT_APIS: return "OpenGL_ES";
    case EGL_EXTENSIONS: return "EGL_KHR_lock_surface";
    default:
        g_error = EGL_BAD_PARAMETER;
        return NULL;
    }
}

EGLBoolean eglGetConfigs(EGLDisplay display, EGLConfig *configs, EGLint size, EGLint *count)
{
    if (!display_ok(display)) {
        return 0;
    }
    if (!count) {
        return fail(EGL_BAD_PARAMETER);
    }
    EGLint n = 0;
    for (int i = 0; i < g_config_count && (!configs || n < size); ++i, ++n) {
        if (configs) {
            configs[n] = &g_configs[i];
        }
    }
    *count = n;
    return ok();
}

EGLBoolean eglGetConfigAttrib(EGLDisplay display, EGLConfig config, EGLint name, EGLint *value)
{
    const Config *c = config_of(config);
    if (!display_ok(display)) {
        return 0;
    }
    if (!c) {
        return fail(EGL_BAD_CONFIG);
    }
    if (!value) {
        return fail(EGL_BAD_PARAMETER);
    }
    switch (name) {
    case EGL_CONFIG_ID: *value = c->id; break;
    case EGL_RED_SIZE: *value = c->red; break;
    case EGL_GREEN_SIZE: *value = c->green; break;
    case EGL_BLUE_SIZE: *value = c->blue; break;
    case EGL_ALPHA_SIZE: *value = c->alpha; break;
    case EGL_BUFFER_SIZE: *value = c->buffer; break;
    case EGL_SURFACE_TYPE: *value = EGL_WINDOW_BIT | (c->lockable ? EGL_LOCK_SURFACE_BIT_KHR : 0); break;
    case EGL_RENDERABLE_TYPE:
    case EGL_CONFORMANT: *value = c->es2 ? EGL_OPENGL_ES2_BIT : 0; break;
    case EGL_CONFIG_CAVEAT:
    case EGL_TRANSPARENT_TYPE: *value = EGL_NONE; break;
    case EGL_NATIVE_VISUAL_ID: *value = c->id; break;
    case EGL_MATCH_FORMAT_KHR:
        *value = c->buffer == 16 ? EGL_FORMAT_RGB_565_EXACT_KHR
                                 : c->alpha ? EGL_FORMAT_RGBA_8888_EXACT_KHR : EGL_NONE;
        break;
    case EGL_DEPTH_SIZE:
    case EGL_STENCIL_SIZE:
    case EGL_SAMPLES:
    case EGL_SAMPLE_BUFFERS:
    case EGL_LEVEL:
    case EGL_NATIVE_RENDERABLE:
    case EGL_NATIVE_VISUAL_TYPE: *value = 0; break;
    default: return fail(EGL_BAD_ATTRIBUTE);
    }
    return ok();
}

EGLBoolean eglBindAPI(EGLenum api)
{
    return api == EGL_OPENGL_ES_API ? ok() : fail(EGL_BAD_PARAMETER);
}

EGLContext eglCreateContext(EGLDisplay display, EGLConfig config, EGLContext share, const EGLint *attributes)
{
    const Config *c = config_of(config);
    (void)share;
    (void)attributes;
    if (!display_ok(display)) {
        return NULL;
    }
    if (!c || !c->es2) {
        g_error = c ? EGL_BAD_MATCH : EGL_BAD_CONFIG;
        return NULL;
    }
    Context *context = (Context *)calloc(1, sizeof(*context));
    if (!context) {
        g_error = EGL_BAD_ALLOC;
        return NULL;
    }
    context->magic = CONTEXT_MAGIC;
    g_error = EGL_SUCCESS;
    return context;
}

EGLBoolean eglDestroyContext(EGLDisplay display, EGLContext handle)
{
    Context *context = (Context *)handle;
    if (!display_ok(display)) {
        return 0;
    }
    if (!context || context->magic != CONTEXT_MAGIC) {
        return fail(EGL_BAD_CONTEXT);
    }
    if (g_current == context) {
        g_current = NULL;
        g_draw = NULL;
    }
    context->magic = 0;
    free(context);
    return ok();
}

EGLSurface eglCreateWindowSurface(EGLDisplay display, EGLConfig config, void *native, const EGLint *attributes)
{
    const Config *c = config_of(config);
    SimKdWindow *window = (SimKdWindow *)native;
    (void)attributes;
    if (!display_ok(display)) {
        return NULL;
    }
    if (!c) {
        g_error = EGL_BAD_CONFIG;
        return NULL;
    }
    if (!window || window->magic != SIM_KD_WINDOW_MAGIC || !window->native_id || !window->shm) {
        g_error = EGL_BAD_NATIVE_WINDOW;
        return NULL;
    }
    if (sim_kd_fault("surface")) {
        g_error = EGL_BAD_ALLOC;
        return NULL;
    }
    Surface *s = (Surface *)calloc(1, sizeof(*s));
    if (s) {
        s->pitch = window->width * (c->buffer / 8);
        s->bitmap = (uint8_t *)calloc((size_t)s->pitch, (size_t)window->height);
    }
    if (!s || !s->bitmap) {
        free(s);
        g_error = EGL_BAD_ALLOC;
        return NULL;
    }
    s->magic = SURFACE_MAGIC;
    s->config = c;
    s->window = window;
    g_error = EGL_SUCCESS;
    return s;
}

EGLBoolean eglDestroySurface(EGLDisplay display, EGLSurface handle)
{
    Surface *s = surface_of(handle);
    if (!display_ok(display)) {
        return 0;
    }
    if (!s) {
        return fail(EGL_BAD_SURFACE);
    }
    if (g_draw == s) {
        g_draw = NULL;
    }
    s->magic = 0;
    free(s->bitmap);
    free(s);
    return ok();
}

EGLBoolean eglMakeCurrent(EGLDisplay display, EGLSurface draw, EGLSurface read, EGLContext handle)
{
    Context *context = (Context *)handle;
    Surface *s = surface_of(draw);
    (void)read;
    if (!display_ok(display)) {
        return 0;
    }
    if (!context && !draw) {
        g_current = NULL;
        g_draw = NULL;
        return ok();
    }
    if (!context || context->magic != CONTEXT_MAGIC) {
        return fail(EGL_BAD_CONTEXT);
    }
    if (!s) {
        return fail(EGL_BAD_SURFACE);
    }
    if (s->locked) {
        return fail(EGL_BAD_ACCESS); /* a locked surface cannot be current */
    }
    g_current = context;
    g_draw = s;
    return ok();
}

EGLBoolean eglQuerySurface(EGLDisplay display, EGLSurface handle, EGLint name, EGLint *value)
{
    Surface *s = surface_of(handle);
    if (!display_ok(display)) {
        return 0;
    }
    if (!s) {
        return fail(EGL_BAD_SURFACE);
    }
    if (!value) {
        return fail(EGL_BAD_PARAMETER);
    }
    const Config *c = s->config;
    const int wide = c->buffer == 32;
    switch (name) {
    case EGL_WIDTH: *value = s->window->width; return ok();
    case EGL_HEIGHT: *value = s->window->height; return ok();
    case EGL_CONFIG_ID: *value = c->id; return ok();
    default: break;
    }
    if (name < EGL_BITMAP_POINTER_KHR || name > EGL_BITMAP_PIXEL_ALPHA_OFFSET_KHR) {
        return fail(EGL_BAD_ATTRIBUTE);
    }
    if (!s->locked) {
        return fail(EGL_BAD_ACCESS); /* the bitmap exists only while locked */
    }
    switch (name) {
    case EGL_BITMAP_POINTER_KHR: *value = (EGLint)(uintptr_t)s->bitmap; break;
    case EGL_BITMAP_PITCH_KHR: *value = s->pitch; break;
    case EGL_BITMAP_ORIGIN_KHR: *value = EGL_UPPER_LEFT_KHR; break;
    case EGL_BITMAP_PIXEL_RED_OFFSET_KHR: *value = wide ? 16 : 11; break;
    case EGL_BITMAP_PIXEL_GREEN_OFFSET_KHR: *value = wide ? 8 : 5; break;
    case EGL_BITMAP_PIXEL_BLUE_OFFSET_KHR: *value = 0; break;
    case EGL_BITMAP_PIXEL_ALPHA_OFFSET_KHR: *value = wide && c->alpha ? 24 : 0; break;
    default: return fail(EGL_BAD_ATTRIBUTE);
    }
    return ok();
}

EGLBoolean eglLockSurfaceKHR(EGLDisplay display, EGLSurface handle, const EGLint *attributes)
{
    Surface *s = surface_of(handle);
    (void)attributes;
    if (!display_ok(display)) {
        return 0;
    }
    if (!s) {
        return fail(EGL_BAD_SURFACE);
    }
    if (!s->config->lockable) {
        return fail(EGL_BAD_ACCESS);
    }
    if (s->locked || g_draw == s) {
        return fail(EGL_BAD_ACCESS); /* locked already, or current to a context */
    }
    if (sim_kd_fault("lock")) {
        return fail(EGL_BAD_ACCESS);
    }
    s->locked = 1;
    return ok();
}

EGLBoolean eglUnlockSurfaceKHR(EGLDisplay display, EGLSurface handle)
{
    Surface *s = surface_of(handle);
    if (!display_ok(display)) {
        return 0;
    }
    if (!s) {
        return fail(EGL_BAD_SURFACE);
    }
    if (!s->locked) {
        return fail(EGL_BAD_ACCESS);
    }
    s->locked = 0;
    return ok();
}

/* The surface's pixels as the compositor takes them: B, G, R, X bytes. */
static void to_bgrx(const Surface *s)
{
    const SimKdWindow *w = s->window;
    for (int y = 0; y < w->height; ++y) {
        const uint8_t *in = s->bitmap + (size_t)y * (size_t)s->pitch;
        uint8_t *out = w->shm + (size_t)y * (size_t)w->width * 4u;
        if (s->config->buffer == 32) {
            memcpy(out, in, (size_t)w->width * 4u);
            continue;
        }
        for (int x = 0; x < w->width; ++x) {
            uint16_t v;
            memcpy(&v, in + x * 2, 2);
            out[x * 4 + 0] = (uint8_t)((v & 31u) * 255u / 31u);
            out[x * 4 + 1] = (uint8_t)((v >> 5 & 63u) * 255u / 63u);
            out[x * 4 + 2] = (uint8_t)((v >> 11 & 31u) * 255u / 31u);
            out[x * 4 + 3] = 0xff;
        }
    }
}

EGLBoolean eglSwapBuffers(EGLDisplay display, EGLSurface handle)
{
    Surface *s = surface_of(handle);
    char value[8];
    if (!display_ok(display)) {
        return 0;
    }
    if (!s) {
        return fail(EGL_BAD_SURFACE);
    }
    if (s->locked) {
        return fail(EGL_BAD_ACCESS);
    }
    if (sim_kd_fault("swap")) {
        return fail(EGL_BAD_SURFACE);
    }
    if (sim_kd_conf("swap_needs_context", value, sizeof(value)) && value[0] == '1' && g_draw != s) {
        return fail(EGL_BAD_SURFACE);
    }
    SimKdWindow *w = s->window;
    to_bgrx(s);
    SimDevPost post;
    memset(&post, 0, sizeof(post));
    post.native_id = w->native_id;
    post.width = (uint32_t)w->width;
    post.height = (uint32_t)w->height;
    post.stride = (uint32_t)w->width * 4u;
    post.format = SIM_GPU_FMT_RGBX8888;
    post.bytes = post.stride * post.height;
    snprintf(post.shm_name, sizeof(post.shm_name), "%s", w->shm_name);
    if (devctl(w->fd, DCMD_SIM_WIN_POST, &post, sizeof(post), NULL) != EOK) {
        return fail(EGL_BAD_SURFACE);
    }
    return ok();
}

/* glClear of libGLESv2_CM.so: the colour over the current draw surface. */
void sim_egl_clear(float red, float green, float blue)
{
    Surface *s = g_draw;
    if (!s || s->locked) {
        return;
    }
    const unsigned r = (unsigned)(red * 255.0f + 0.5f) & 255u, g = (unsigned)(green * 255.0f + 0.5f) & 255u,
                   b = (unsigned)(blue * 255.0f + 0.5f) & 255u;
    const uint32_t wide = 0xff000000u | r << 16 | g << 8 | b;
    const uint16_t narrow = (uint16_t)((r >> 3) << 11 | (g >> 2) << 5 | (b >> 3));
    for (int y = 0; y < s->window->height; ++y) {
        uint8_t *row = s->bitmap + (size_t)y * (size_t)s->pitch;
        for (int x = 0; x < s->window->width; ++x) {
            if (s->config->buffer == 32) {
                memcpy(row + x * 4, &wide, 4);
            } else {
                memcpy(row + x * 2, &narrow, 2);
            }
        }
    }
}

void *eglGetProcAddress(const char *name)
{
    if (name && !strcmp(name, "eglLockSurfaceKHR")) {
        return (void *)eglLockSurfaceKHR;
    }
    if (name && !strcmp(name, "eglUnlockSurfaceKHR")) {
        return (void *)eglUnlockSurfaceKHR;
    }
    return NULL;
}
