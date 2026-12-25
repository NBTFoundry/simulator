/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Host GPU command-stream executor & Layer 0x80000000 compositor (`nbt-sim-gpu`).
 * Shared by ARMv7 NBT EVO and future x86 NBT targets.
 *
 * - Maps the 32 MiB QEMU ivshmem-plain file shared with guest `sim-screen`.
 * - Executes guest GLES 2.0 command batches via NBTFoundry SDK's gl_runner.c
 *   inside per-surface shared EGLContexts backed by offscreen FBOs.
 * - Composites CPU (BGRX/BGRA) and GL (RGBA FBO) surfaces back-to-front.
 * - Supports headless Mesa surfaceless EGL and windowed SDL2/EGL output.
 * - Serves JSON control commands (status, screenshot PNG/BMP, gl_save, gl_hold, gl_load, gl_release, quit) on --ctrl.
 * - Plays the unit's sound (the guest's audio ring, sim_audio_proto.h) in a window
 *   (--audio off: counted only, as headless runs do).
 */
#include <EGL/egl.h>
#include <GLES2/gl2.h>
#include <stdbool.h>
#include <SDL.h>
#include <SDL_syswm.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include <zlib.h>

#include "gl_runner.h"
#include "gl_client.h"
#include "gl_snapshot.h"
#include "sim_gpu_proto.h"
#include "sim_audio_proto.h"

#ifndef EGL_PLATFORM_SURFACELESS_MESA
#define EGL_PLATFORM_SURFACELESS_MESA 0x31DD
#endif
#ifndef EGL_PLATFORM_X11_EXT
#define EGL_PLATFORM_X11_EXT 0x31D5
#endif

typedef EGLDisplay (EGLAPIENTRY *FnGetPlatformDisplay)(EGLenum, void *, const EGLint *);

typedef void (GL_APIENTRY *FnBindFramebuffer)(GLenum, GLuint);
typedef void (GL_APIENTRY *FnReadPixels)(GLint, GLint, GLsizei, GLsizei, GLenum, GLenum, void *);
typedef void (GL_APIENTRY *FnPixelStorei)(GLenum, GLint);
typedef void (GL_APIENTRY *FnGetInfoLog)(GLuint, GLsizei, GLsizei *, GLchar *);

struct HostGlSurface {
    int used;
    uint32_t surface_id;
    uint32_t width;
    uint32_t height;
    uint32_t format;
    EGLContext ctx;
    GLuint fbo;
    GLuint color_tex;
    GLuint shown_tex; /* the last frame the guest finished: what the compositor draws */
    GLuint depth_rbo;
    GLuint stencil_rbo;
    GLuint guest_fbo; /* the framebuffer the guest has bound (0: its window, `fbo`) */
};

struct HostCpuTex {
    int used;
    uint32_t surface_id;
    uint32_t width;
    uint32_t height;
    uint32_t frame_seq;
    GLuint tex;
};

static volatile sig_atomic_t g_running = 1;
static int g_headless = 1;
static int g_panel_w = (int)SIM_GPU_PANEL_W;
static int g_panel_h = (int)SIM_GPU_PANEL_H;
static const char *g_shm_path = NULL;
static const char *g_ctrl_path = NULL;
static const char *g_title = NULL;

/* The window's input, as the iDrive controller (sim-most ctl's words), for the
 * supervisor to fetch with the "events" command; a file dropped on the window
 * comes as "drop <path>". */
#define SIM_EVENTS 64
static char g_events[SIM_EVENTS][1024];
static int g_events_n = 0;

static void queue_event(const char *ev, int room)
{
    if (g_events_n < room) {
        snprintf(g_events[g_events_n++], sizeof g_events[0], "%s", ev);
    }
}

/* The last places are for the releases of held keys: the unit would take a lost one for held. */
static void push_event(const char *ev)
{
    queue_event(ev, SIM_EVENTS - 8);
}

/* The knob's press, BACK, MENU and OPTION are held as long as the key or the button is. */
#define LEFT_BUTTON SDL_NUM_SCANCODES
#define RIGHT_BUTTON (SDL_NUM_SCANCODES + 1)
static const char *g_held_key[SDL_NUM_SCANCODES + 2]; /* by scancode, then the buttons */
static bool g_redraw = false;

static void key_down(int slot, const char *name)
{
    char ev[32];
    if (g_held_key[slot] || g_events_n >= SIM_EVENTS - 8) return;
    g_held_key[slot] = name;
    snprintf(ev, sizeof ev, "%s down", name);
    push_event(ev);
}

static void key_up(int slot)
{
    char ev[32];
    if (!g_held_key[slot]) return;
    snprintf(ev, sizeof ev, "%s up", g_held_key[slot]);
    g_held_key[slot] = NULL;
    queue_event(ev, SIM_EVENTS);
}

static void turned(int steps)
{
    char ev[32];
    snprintf(ev, sizeof ev, "turn %d", steps);
    push_event(ev);
}

/* Ctrl and the left button: a finger on the unit's touch screen (NBT EVO), at the panel's pixels. */
static bool g_finger = false;

static void finger(const char *what, Uint32 window, int x, int y)
{
    static Uint32 last = 0;
    char ev[48];
    int w = 0, h = 0;
    SDL_Window *win = SDL_GetWindowFromID(window);
    const bool move = !strcmp(what, "move"), up = !strcmp(what, "up");
    if (win) SDL_GetWindowSize(win, &w, &h);
    if (w <= 0 || h <= 0 || (move && SDL_GetTicks() - last < 30)) return;
    last = SDL_GetTicks();
    x = x < 0 ? 0 : x >= w ? w - 1 : x;
    y = y < 0 ? 0 : y >= h ? h - 1 : y;
    snprintf(ev, sizeof ev, "touch %s %d %d", what, x * g_panel_w / w, y * g_panel_h / h);
    if (up) queue_event(ev, SIM_EVENTS);
    else push_event(ev);
    g_finger = !up;
}

static void window_event(const SDL_Event *ev)
{
    if (ev->type == SDL_QUIT) {
        g_running = 0;
    } else if (ev->type == SDL_KEYDOWN) {
        const SDL_Keycode k = ev->key.keysym.sym;
        const int slot = ev->key.keysym.scancode;
        const bool shift = (ev->key.keysym.mod & KMOD_SHIFT) != 0;
        /* A key kept down goes on turning; anything else counts once. */
        if (!shift && (k == SDLK_DOWN || k == SDLK_UP)) turned(k == SDLK_DOWN ? 1 : -1);
        else if (ev->key.repeat) return;
        else if (k == SDLK_DOWN) push_event("tilt down");
        else if (k == SDLK_UP) push_event("tilt up");
        else if (k == SDLK_RIGHT) push_event("tilt right");
        else if (k == SDLK_LEFT) push_event("tilt left");
        else if (k == SDLK_RETURN || k == SDLK_KP_ENTER || k == SDLK_SPACE) key_down(slot, "push");
        else if (k == SDLK_BACKSPACE || k == SDLK_ESCAPE) key_down(slot, "key back");
        else if (k == SDLK_HOME || k == SDLK_m) key_down(slot, "key menu");
        else if (k == SDLK_o) key_down(slot, "key option");
    } else if (ev->type == SDL_KEYUP) { /* also sent for a held key when the window loses the keyboard */
        key_up(ev->key.keysym.scancode);
    } else if (ev->type == SDL_MOUSEWHEEL) {
        if (ev->wheel.y) turned(-ev->wheel.y);
    } else if (ev->type == SDL_MOUSEBUTTONDOWN) {
        if (ev->button.button == SDL_BUTTON_LEFT && (SDL_GetModState() & KMOD_CTRL))
            finger("down", ev->button.windowID, ev->button.x, ev->button.y);
        else if (ev->button.button == SDL_BUTTON_LEFT) key_down(LEFT_BUTTON, "push");
        else if (ev->button.button == SDL_BUTTON_RIGHT) key_down(RIGHT_BUTTON, "key back");
    } else if (ev->type == SDL_MOUSEBUTTONUP) {
        if (ev->button.button == SDL_BUTTON_LEFT && g_finger)
            finger("up", ev->button.windowID, ev->button.x, ev->button.y);
        else if (ev->button.button == SDL_BUTTON_LEFT) key_up(LEFT_BUTTON);
        else if (ev->button.button == SDL_BUTTON_RIGHT) key_up(RIGHT_BUTTON);
    } else if (ev->type == SDL_MOUSEMOTION) {
        if (g_finger) finger("move", ev->motion.windowID, ev->motion.x, ev->motion.y);
    } else if (ev->type == SDL_WINDOWEVENT) {
        if (ev->window.event == SDL_WINDOWEVENT_EXPOSED) g_redraw = true;
    } else if (ev->type == SDL_DROPFILE) {
        char line[1024];
        snprintf(line, sizeof line, "drop %s", ev->drop.file);
        push_event(line);
        SDL_free(ev->drop.file);
    }
}

static uint8_t *g_bar2 = NULL;
static size_t g_bar2_size = SIM_GPU_BAR2_SIZE;
static volatile SimGpuHeader *g_hdr = NULL;
static int g_ctrl_fd = -1;

static SDL_Window *g_sdl_win = NULL;
static EGLDisplay g_dpy = EGL_NO_DISPLAY;
static EGLConfig g_cfg = NULL;
static EGLContext g_comp_ctx = EGL_NO_CONTEXT;
static EGLSurface g_comp_surf = EGL_NO_SURFACE; /* EGL_NO_SURFACE, pbuffer, or SDL window */
static GLuint g_comp_fbo = 0;
static GLuint g_comp_tex = 0;
static GLuint g_comp_prog = 0;
static GLint g_u_tex = -1;
static GLint g_u_swizzle = -1;
static GLint g_u_flip_y = -1;
static GLint g_u_has_alpha = -1;
static GLint g_u_opacity = -1;
static GLint g_u_uv_rect = -1;
static char g_gl_renderer[256];

static struct HostGlSurface g_gl_surfs[SIM_GPU_MAX_SURFACES];
static struct GlClient *g_gl_clients[SIM_GPU_MAX_SURFACES]; /* of the surface in the same place */
static unsigned g_gl_refused = 0; /* batches a guest sent that did not run to their end */
static struct HostCpuTex g_cpu_texs[SIM_GPU_MAX_SURFACES];
static uint32_t g_host_frame_seq = 0;
static int g_held = 0; /* the guest's requests wait (gl_hold) */

/* Real driver hooks wrapped while executing guest batches */
static FnBindFramebuffer g_real_bind_fb = NULL;
static FnReadPixels g_real_read_pixels = NULL;
static FnPixelStorei g_real_pixel_storei = NULL;
static FnGetInfoLog g_real_get_shader_log = NULL;
static FnGetInfoLog g_real_get_program_log = NULL;
static FnGetInfoLog g_real_get_shader_src = NULL;
static void (GL_APIENTRY *g_real_delete_fbs)(GLsizei, const GLuint *) = NULL;
static void (GL_APIENTRY *g_real_get_integerv)(GLenum, GLint *) = NULL;
static struct HostGlSurface *g_run_surf = NULL; /* whose batch runs */
static GLuint g_active_fbo = 0;
static uint32_t g_result_bytes = 0;
static uint32_t g_pack_align = 4;

static void on_signal(int sig)
{
    (void)sig;
    g_running = 0;
}

static void bump_result_bytes(uint64_t bytes)
{
    if (bytes > NBTGL_RESULT_SIZE) {
        bytes = NBTGL_RESULT_SIZE;
    }
    if ((uint32_t)bytes > g_result_bytes) {
        g_result_bytes = (uint32_t)bytes;
    }
}

static void GL_APIENTRY wrap_bind_framebuffer(GLenum target, GLuint fb)
{
    if (g_run_surf) {
        g_run_surf->guest_fbo = fb;
    }
    g_real_bind_fb(target, fb == 0 ? g_active_fbo : fb);
}

/* Deleting the bound framebuffer binds 0, the guest's window. */
static void GL_APIENTRY wrap_delete_framebuffers(GLsizei n, const GLuint *fbs)
{
    g_real_delete_fbs(n, fbs);
    for (GLsizei i = 0; g_run_surf && fbs && i < n; ++i) {
        if (fbs[i] != 0 && fbs[i] == g_run_surf->guest_fbo) {
            wrap_bind_framebuffer(GL_FRAMEBUFFER, 0);
        }
    }
}

/* The guest's window is its framebuffer 0, whatever holds it here. */
static void GL_APIENTRY wrap_get_integerv(GLenum pname, GLint *v)
{
    g_real_get_integerv(pname, v);
    if (pname == GL_FRAMEBUFFER_BINDING && v && (GLuint)*v == g_active_fbo) {
        *v = 0;
    }
}

static void GL_APIENTRY wrap_pixel_storei(GLenum pname, GLint param)
{
    if (pname == GL_PACK_ALIGNMENT && (param == 1 || param == 2 || param == 4 || param == 8)) {
        g_pack_align = (uint32_t)param;
    }
    g_real_pixel_storei(pname, param);
}

static void GL_APIENTRY wrap_read_pixels(GLint x, GLint y, GLsizei w, GLsizei h,
                                         GLenum fmt, GLenum type, void *pixels)
{
    size_t sz = nbtgl_image_size((uint32_t)w, (uint32_t)h, fmt, type, g_pack_align);
    bump_result_bytes(4u + (uint64_t)sz);
    g_real_read_pixels(x, y, w, h, fmt, type, pixels);
}

static void GL_APIENTRY wrap_get_shader_log(GLuint shader, GLsizei bufSize,
                                            GLsizei *len, GLchar *log)
{
    if (bufSize > 0) {
        bump_result_bytes(8u + NBTGL_PAD((uint64_t)bufSize));
    }
    g_real_get_shader_log(shader, bufSize, len, log);
}

static void GL_APIENTRY wrap_get_program_log(GLuint prog, GLsizei bufSize,
                                             GLsizei *len, GLchar *log)
{
    if (bufSize > 0) {
        bump_result_bytes(8u + NBTGL_PAD((uint64_t)bufSize));
    }
    g_real_get_program_log(prog, bufSize, len, log);
}

static void GL_APIENTRY wrap_get_shader_src(GLuint shader, GLsizei bufSize,
                                            GLsizei *len, GLchar *src)
{
    if (bufSize > 0) {
        bump_result_bytes(8u + NBTGL_PAD((uint64_t)bufSize));
    }
    g_real_get_shader_src(shader, bufSize, len, src);
}

static void (GL_APIENTRY *g_real_link_program)(GLuint) = NULL;

static void GL_APIENTRY wrap_link_program(GLuint prog)
{
    glsnap_linking(prog);
    g_real_link_program(prog);
}

static void *gles_lookup(const char *name)
{
    static void *gles_lib = NULL;
    if (!gles_lib) {
        gles_lib = dlopen("libGLESv2.so.2", RTLD_NOW | RTLD_GLOBAL);
        if (!gles_lib) {
            gles_lib = dlopen("libGLESv2.so", RTLD_NOW | RTLD_GLOBAL);
        }
    }
    void *p = (void *)(uintptr_t)eglGetProcAddress(name);
    if (!p && gles_lib) {
        p = dlsym(gles_lib, name);
    }
    if (!p) {
        p = dlsym(RTLD_DEFAULT, name);
    }
    return p;
}

static int make_comp_current(void)
{
    return eglMakeCurrent(g_dpy, g_comp_surf, g_comp_surf, g_comp_ctx) == EGL_TRUE ? 0 : -1;
}

static GLuint compile_shader(GLenum type, const char *src)
{
    GLuint sh = glCreateShader(type);
    glShaderSource(sh, 1, &src, NULL);
    glCompileShader(sh);
    GLint ok = 0;
    glGetShaderiv(sh, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[512];
        GLsizei n = 0;
        glGetShaderInfoLog(sh, sizeof(log) - 1, &n, log);
        log[n] = '\0';
        fprintf(stderr, "nbt-sim-gpu: compositor shader error: %s\n", log);
        glDeleteShader(sh);
        return 0;
    }
    return sh;
}

static int init_compositor_resources(void)
{
    const char *vsrc =
        "attribute vec2 a_pos;\n"
        "attribute vec2 a_uv;\n"
        "varying vec2 v_uv;\n"
        "void main() { v_uv = a_uv; gl_Position = vec4(a_pos, 0.0, 1.0); }\n";
    const char *fsrc =
        "precision mediump float;\n"
        "varying vec2 v_uv;\n"
        "uniform sampler2D u_tex;\n"
        "uniform float u_swizzle;\n"
        "uniform float u_flip_y;\n"
        "uniform float u_has_alpha;\n"
        "uniform float u_opacity;\n"
        "uniform vec4 u_uv_rect;\n"
        "void main() {\n"
        "  vec2 uv = vec2(v_uv.x, u_flip_y > 0.5 ? (1.0 - v_uv.y) : v_uv.y);\n"
        "  uv = u_uv_rect.xy + uv * u_uv_rect.zw;\n"
        "  vec4 c = texture2D(u_tex, uv);\n"
        "  vec3 rgb = u_swizzle > 0.5 ? c.bgr : c.rgb;\n"
        "  float a = (u_has_alpha > 0.5 ? c.a : 1.0) * u_opacity;\n"
        "  gl_FragColor = vec4(rgb, a);\n"
        "}\n";
    GLuint vs = compile_shader(GL_VERTEX_SHADER, vsrc);
    GLuint fs = compile_shader(GL_FRAGMENT_SHADER, fsrc);
    if (!vs || !fs) {
        return -1;
    }
    g_comp_prog = glCreateProgram();
    glAttachShader(g_comp_prog, vs);
    glAttachShader(g_comp_prog, fs);
    glBindAttribLocation(g_comp_prog, 0, "a_pos");
    glBindAttribLocation(g_comp_prog, 1, "a_uv");
    glLinkProgram(g_comp_prog);
    glDetachShader(g_comp_prog, vs); /* else they and their names stay with it */
    glDetachShader(g_comp_prog, fs);
    glDeleteShader(vs);
    glDeleteShader(fs);
    GLint linked = 0;
    glGetProgramiv(g_comp_prog, GL_LINK_STATUS, &linked);
    if (!linked) {
        fprintf(stderr, "nbt-sim-gpu: compositor program link failed\n");
        return -1;
    }
    g_u_tex = glGetUniformLocation(g_comp_prog, "u_tex");
    g_u_swizzle = glGetUniformLocation(g_comp_prog, "u_swizzle");
    g_u_flip_y = glGetUniformLocation(g_comp_prog, "u_flip_y");
    g_u_has_alpha = glGetUniformLocation(g_comp_prog, "u_has_alpha");
    g_u_opacity = glGetUniformLocation(g_comp_prog, "u_opacity");
    g_u_uv_rect = glGetUniformLocation(g_comp_prog, "u_uv_rect");

    glGenTextures(1, &g_comp_tex); /* in a window too: a snapshot's names fit both */
    glGenFramebuffers(1, &g_comp_fbo);
    if (g_headless) {
        glBindTexture(GL_TEXTURE_2D, g_comp_tex);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, g_panel_w, g_panel_h, 0,
                     GL_RGBA, GL_UNSIGNED_BYTE, NULL);

        glBindFramebuffer(GL_FRAMEBUFFER, g_comp_fbo);
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0,
                               GL_TEXTURE_2D, g_comp_tex, 0);
        if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) {
            fprintf(stderr, "nbt-sim-gpu: headless composite FBO incomplete\n");
            return -1;
        }
    }
    return 0;
}

static int create_comp_ctx(void)
{
    const EGLint ctx_attr[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
    g_comp_ctx = eglCreateContext(g_dpy, g_cfg, EGL_NO_CONTEXT, ctx_attr);
    if (g_comp_ctx == EGL_NO_CONTEXT) {
        fprintf(stderr, "nbt-sim-gpu: eglCreateContext failed err=0x%x\n", eglGetError());
        return -1;
    }
    if (make_comp_current() != 0) {
        if (g_headless && g_comp_surf == EGL_NO_SURFACE) {
            const EGLint pb_attr[] = { EGL_WIDTH, 16, EGL_HEIGHT, 16, EGL_NONE };
            g_comp_surf = eglCreatePbufferSurface(g_dpy, g_cfg, pb_attr);
        }
        if (g_comp_surf == EGL_NO_SURFACE || make_comp_current() != 0) {
            fprintf(stderr, "nbt-sim-gpu: eglMakeCurrent failed err=0x%x\n", eglGetError());
            return -1;
        }
    }
    return 0;
}

static int init_egl(void)
{
    FnGetPlatformDisplay get_plat =
        (FnGetPlatformDisplay)(uintptr_t)eglGetProcAddress("eglGetPlatformDisplayEXT");
    if (!get_plat) {
        get_plat = (FnGetPlatformDisplay)(uintptr_t)eglGetProcAddress("eglGetPlatformDisplay");
    }

    if (!g_headless) {
        /* X11 or XWayland: EGL takes the window as it is. */
        SDL_SetHint(SDL_HINT_VIDEODRIVER, "x11");
        if (SDL_Init(SDL_INIT_VIDEO) != 0) {
            fprintf(stderr, "nbt-sim-gpu: no window: %s\n", SDL_GetError());
            return -1;
        }
        char title[256];
        if (g_title) {
            snprintf(title, sizeof(title), "%s", g_title);
        } else {
            snprintf(title, sizeof(title), "NBTFoundry Simulator (%dx%d)", g_panel_w, g_panel_h);
        }
        g_sdl_win = SDL_CreateWindow(title, SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED,
                                     g_panel_w, g_panel_h, SDL_WINDOW_SHOWN);
        SDL_SysWMinfo wm;
        SDL_VERSION(&wm.version);
        if (!g_sdl_win || !SDL_GetWindowWMInfo(g_sdl_win, &wm) || wm.subsystem != SDL_SYSWM_X11) {
            fprintf(stderr, "nbt-sim-gpu: no window: %s\n", SDL_GetError());
            return -1;
        }
        g_dpy = get_plat ? get_plat(EGL_PLATFORM_X11_EXT, wm.info.x11.display, NULL)
                         : eglGetDisplay((EGLNativeDisplayType)wm.info.x11.display);
        if (g_dpy != EGL_NO_DISPLAY && eglInitialize(g_dpy, NULL, NULL) && eglBindAPI(EGL_OPENGL_ES_API)) {
            const EGLint attr[] = {
                EGL_SURFACE_TYPE, EGL_WINDOW_BIT,
                EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
                EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8,
                EGL_NONE
            };
            EGLint n = 0;
            if (eglChooseConfig(g_dpy, attr, &g_cfg, 1, &n) && n >= 1) {
                g_comp_surf = eglCreateWindowSurface(
                    g_dpy, g_cfg, (EGLNativeWindowType)(uintptr_t)wm.info.x11.window, NULL);
            }
        }
        if (g_comp_surf == EGL_NO_SURFACE) {
            fprintf(stderr, "nbt-sim-gpu: no window: OpenGL ES cannot draw in it (EGL 0x%x)\n", eglGetError());
            return -1;
        }
    }

    if (g_headless) {
        g_dpy = get_plat
            ? get_plat(EGL_PLATFORM_SURFACELESS_MESA, EGL_DEFAULT_DISPLAY, NULL)
            : eglGetDisplay(EGL_DEFAULT_DISPLAY);
        if (g_dpy == EGL_NO_DISPLAY) {
            fprintf(stderr, "nbt-sim-gpu: eglGetDisplay(surfaceless) failed err=0x%x\n", eglGetError());
            return -1;
        }
        EGLint maj = 0, min = 0;
        if (!eglInitialize(g_dpy, &maj, &min) || !eglBindAPI(EGL_OPENGL_ES_API)) {
            fprintf(stderr, "nbt-sim-gpu: eglInitialize failed err=0x%x\n", eglGetError());
            return -1;
        }
        const EGLint attr_pb[] = {
            EGL_SURFACE_TYPE, EGL_PBUFFER_BIT,
            EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
            EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
            EGL_NONE
        };
        const EGLint attr_any[] = {
            EGL_SURFACE_TYPE, EGL_DONT_CARE,
            EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
            EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8,
            EGL_NONE
        };
        EGLint n = 0;
        if ((!eglChooseConfig(g_dpy, attr_pb, &g_cfg, 1, &n) || n < 1) &&
            (!eglChooseConfig(g_dpy, attr_any, &g_cfg, 1, &n) || n < 1)) {
            fprintf(stderr, "nbt-sim-gpu: eglChooseConfig failed err=0x%x\n", eglGetError());
            return -1;
        }
        g_comp_surf = EGL_NO_SURFACE;
    }

    if (create_comp_ctx() != 0) {
        return -1;
    }

    /* A frame never waits for the desktop: a covered or minimised window would stop the unit. */
    if (!g_headless) eglSwapInterval(g_dpy, 0);

    const char *ren = (const char *)glGetString(GL_RENDERER);
    snprintf(g_gl_renderer, sizeof(g_gl_renderer), "%s", ren ? ren : "unknown");
    fprintf(stderr, "nbt-sim-gpu: EGL ready (%s, renderer='%s', %dx%d)\n",
            g_headless ? "headless" : "windowed", g_gl_renderer, g_panel_w, g_panel_h);

    int missing = nbtgl_load(gles_lookup);
    if (missing != 0) {
        fprintf(stderr, "nbt-sim-gpu: warning: %d GLES 2.0 entry points missing\n", missing);
    }
    g_real_bind_fb = nbtgl_fn.BindFramebuffer;
    g_real_read_pixels = nbtgl_fn.ReadPixels;
    g_real_pixel_storei = nbtgl_fn.PixelStorei;
    g_real_get_shader_log = nbtgl_fn.GetShaderInfoLog;
    g_real_get_program_log = nbtgl_fn.GetProgramInfoLog;
    g_real_get_shader_src = nbtgl_fn.GetShaderSource;
    g_real_delete_fbs = nbtgl_fn.DeleteFramebuffers;
    g_real_get_integerv = nbtgl_fn.GetIntegerv;
    nbtgl_fn.DeleteFramebuffers = wrap_delete_framebuffers;
    nbtgl_fn.GetIntegerv = wrap_get_integerv;
    nbtgl_fn.BindFramebuffer = wrap_bind_framebuffer;
    nbtgl_fn.ReadPixels = wrap_read_pixels;
    nbtgl_fn.PixelStorei = wrap_pixel_storei;
    nbtgl_fn.GetShaderInfoLog = wrap_get_shader_log;
    nbtgl_fn.GetProgramInfoLog = wrap_get_program_log;
    nbtgl_fn.GetShaderSource = wrap_get_shader_src;
    g_real_link_program = nbtgl_fn.LinkProgram;
    nbtgl_fn.LinkProgram = wrap_link_program;

    return init_compositor_resources();
}

static struct HostGlSurface *find_gl_surf(uint32_t sid)
{
    for (int i = 0; i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        if (g_gl_surfs[i].used && g_gl_surfs[i].surface_id == sid) {
            return &g_gl_surfs[i];
        }
    }
    return NULL;
}

static const volatile SimGpuSurface *find_hdr_surface(uint32_t sid)
{
    for (uint32_t i = 0; i < SIM_GPU_MAX_SURFACES; ++i) {
        if (g_hdr->surfaces[i].surface_id == sid && g_hdr->surfaces[i].native_id != 0) {
            return &g_hdr->surfaces[i];
        }
    }
    return NULL;
}

/* The texture of a window drawn in memory. A new window takes the place of one that is gone:
 * the EntryNav2 numbers every window anew. */
static struct HostCpuTex *get_cpu_tex(uint32_t sid)
{
    struct HostCpuTex *t = NULL;
    for (int i = 0; i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        if (g_cpu_texs[i].used && g_cpu_texs[i].surface_id == sid) {
            return &g_cpu_texs[i];
        }
        if (!g_cpu_texs[i].used || !find_hdr_surface(g_cpu_texs[i].surface_id)) {
            t = &g_cpu_texs[i];
        }
    }
    if (!t) {
        return NULL;
    }
    if (t->used) {
        glDeleteTextures(1, &t->tex);
    }
    memset(t, 0, sizeof(*t));
    t->used = 1;
    t->surface_id = sid;
    glGenTextures(1, &t->tex);
    glBindTexture(GL_TEXTURE_2D, t->tex);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    return t;
}

static GLuint make_window_tex(uint32_t w, uint32_t h)
{
    GLuint tex = 0;
    glGenTextures(1, &tex);
    glBindTexture(GL_TEXTURE_2D, tex);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, (GLsizei)w, (GLsizei)h, 0,
                 GL_RGBA, GL_UNSIGNED_BYTE, NULL);
    return tex;
}

/* The guest's window as it is now becomes what the compositor draws, with the guest's context
 * current. The guest draws on in `color_tex`, and the panel is composed at any time (another
 * window's frame, a screenshot): from there it would show a frame half drawn. */
static void show_window(const struct HostGlSurface *s)
{
    GLint tex = 0;
    glGetIntegerv(GL_TEXTURE_BINDING_2D, &tex);
    glBindFramebuffer(GL_FRAMEBUFFER, s->fbo);
    glBindTexture(GL_TEXTURE_2D, s->shown_tex);
    glCopyTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, 0, 0, (GLsizei)s->width, (GLsizei)s->height);
    glBindTexture(GL_TEXTURE_2D, (GLuint)tex);
    glBindFramebuffer(GL_FRAMEBUFFER, s->guest_fbo ? s->guest_fbo : s->fbo);
}

static void drop_gl_client(const struct HostGlSurface *s)
{
    glclient_free(g_gl_clients[s - g_gl_surfs]);
    g_gl_clients[s - g_gl_surfs] = NULL;
}

static int op_gl_create_ctx(uint32_t sid, uint32_t w, uint32_t h, uint32_t fmt)
{
    if (w == 0 || h == 0 || w > 4096u || h > 4096u) {
        return -EINVAL;
    }
    struct HostGlSurface *old = find_gl_surf(sid);
    if (old) {
        eglMakeCurrent(g_dpy, g_comp_surf, g_comp_surf, old->ctx);
        if (old->fbo) glDeleteFramebuffers(1, &old->fbo);
        if (old->color_tex) glDeleteTextures(1, &old->color_tex);
        if (old->shown_tex) glDeleteTextures(1, &old->shown_tex);
        if (old->depth_rbo) glDeleteRenderbuffers(1, &old->depth_rbo);
        if (old->stencil_rbo) glDeleteRenderbuffers(1, &old->stencil_rbo);
        make_comp_current();
        eglDestroyContext(g_dpy, old->ctx);
        drop_gl_client(old);
        memset(old, 0, sizeof(*old));
    }

    struct HostGlSurface *s = NULL;
    for (int i = 0; i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        if (!g_gl_surfs[i].used) {
            s = &g_gl_surfs[i];
            break;
        }
    }
    if (!s) {
        return -ENOMEM;
    }

    const EGLint ctx_attr[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
    EGLContext ctx = eglCreateContext(g_dpy, g_cfg, g_comp_ctx, ctx_attr);
    if (ctx == EGL_NO_CONTEXT) {
        fprintf(stderr, "nbt-sim-gpu: shared eglCreateContext failed err=0x%x\n", eglGetError());
        return -EIO;
    }
    if (eglMakeCurrent(g_dpy, g_headless ? EGL_NO_SURFACE : g_comp_surf,
                       g_headless ? EGL_NO_SURFACE : g_comp_surf, ctx) != EGL_TRUE) {
        eglDestroyContext(g_dpy, ctx);
        return -EIO;
    }

    s->shown_tex = make_window_tex(w, h);
    s->color_tex = make_window_tex(w, h);

    glGenFramebuffers(1, &s->fbo);
    glBindFramebuffer(GL_FRAMEBUFFER, s->fbo);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0,
                           GL_TEXTURE_2D, s->color_tex, 0);

    /* 24-bit depth with the stencil in one buffer (iDrive asks for 24 bits) when
     * the host has it, else 16-bit depth and a stencil buffer of its own. */
    while (glGetError() != GL_NO_ERROR) {
    }
    glGenRenderbuffers(1, &s->depth_rbo);
    glBindRenderbuffer(GL_RENDERBUFFER, s->depth_rbo);
    glRenderbufferStorage(GL_RENDERBUFFER, 0x88F0 /* GL_DEPTH24_STENCIL8_OES */, (GLsizei)w, (GLsizei)h);
    glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT,
                              GL_RENDERBUFFER, s->depth_rbo);
    glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_STENCIL_ATTACHMENT,
                              GL_RENDERBUFFER, s->depth_rbo);
    if (glGetError() != GL_NO_ERROR ||
        glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) {
        while (glGetError() != GL_NO_ERROR) {
        }
        glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_STENCIL_ATTACHMENT, GL_RENDERBUFFER, 0);
        glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT16, (GLsizei)w, (GLsizei)h);
        glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT,
                                  GL_RENDERBUFFER, s->depth_rbo);

        glGenRenderbuffers(1, &s->stencil_rbo);
        glBindRenderbuffer(GL_RENDERBUFFER, s->stencil_rbo);
        glRenderbufferStorage(GL_RENDERBUFFER, GL_STENCIL_INDEX8, (GLsizei)w, (GLsizei)h);
        glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_STENCIL_ATTACHMENT,
                                  GL_RENDERBUFFER, s->stencil_rbo);
    }

    if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) {
        /* Fallback without separate stencil attachment */
        glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_STENCIL_ATTACHMENT, GL_RENDERBUFFER, 0);
        if (s->stencil_rbo) glDeleteRenderbuffers(1, &s->stencil_rbo);
        s->stencil_rbo = 0;
    }
    if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) {
        fprintf(stderr, "nbt-sim-gpu: surface %u FBO incomplete\n", sid);
        glDeleteFramebuffers(1, &s->fbo);
        glDeleteTextures(1, &s->color_tex);
        glDeleteTextures(1, &s->shown_tex);
        if (s->depth_rbo) glDeleteRenderbuffers(1, &s->depth_rbo);
        make_comp_current();
        eglDestroyContext(g_dpy, ctx);
        memset(s, 0, sizeof(*s));
        return -EIO;
    }

    glViewport(0, 0, (GLsizei)w, (GLsizei)h);
    glClearColor(0.0f, 0.0f, 0.0f, 1.0f);
    glClear(GL_COLOR_BUFFER_BIT);
    s->width = w;
    s->height = h;
    show_window(s);
    glFinish();
    make_comp_current();

    s->used = 1;
    s->surface_id = sid;
    s->format = fmt;
    s->ctx = ctx;

    for (uint32_t i = 0; i < SIM_GPU_MAX_SURFACES; ++i) {
        if (g_hdr->surfaces[i].surface_id == sid) {
            g_hdr->surfaces[i].fbo_id = s->fbo;
            break;
        }
    }
    fprintf(stderr, "nbt-sim-gpu: created GL context surf=%u %ux%u fbo=%u\n",
            sid, w, h, s->fbo);
    return 0;
}

static int op_gl_destroy_ctx(uint32_t sid)
{
    struct HostGlSurface *s = find_gl_surf(sid);
    if (!s) {
        return 0;
    }
    make_comp_current();
    if (s->fbo) glDeleteFramebuffers(1, &s->fbo);
    if (s->color_tex) glDeleteTextures(1, &s->color_tex);
    if (s->shown_tex) glDeleteTextures(1, &s->shown_tex);
    if (s->depth_rbo) glDeleteRenderbuffers(1, &s->depth_rbo);
    if (s->stencil_rbo) glDeleteRenderbuffers(1, &s->stencil_rbo);
    eglDestroyContext(g_dpy, s->ctx);
    drop_gl_client(s);
    memset(s, 0, sizeof(*s));
    return 0;
}

static int op_gl_run(uint32_t sid, uint32_t cmd_bytes, int is_swap, uint32_t *out_res_bytes)
{
    struct HostGlSurface *s = find_gl_surf(sid);
    if (!s) {
        return -ENOENT;
    }
    if (cmd_bytes > NBTGL_CMD_SIZE) {
        return -EFBIG;
    }
    struct GlClient **client = &g_gl_clients[s - g_gl_surfs];
    if (!*client && !(*client = glclient_new())) {
        return -ENOMEM;
    }
    if (eglMakeCurrent(g_dpy, g_headless ? EGL_NO_SURFACE : g_comp_surf,
                       g_headless ? EGL_NO_SURFACE : g_comp_surf, s->ctx) != EGL_TRUE) {
        return -EIO;
    }
    g_active_fbo = s->fbo;
    g_result_bytes = is_swap ? 0u : (4u + 4096u);
    g_pack_align = 4u;
    /* A batch ends wherever the command buffer fills or the guest asks something: the next
     * one goes on with the guest's framebuffer. (Bound to the window instead, an attachment
     * meant for the guest's own would replace the window's picture.) */
    g_run_surf = s;
    g_real_bind_fb(GL_FRAMEBUFFER, s->guest_fbo ? s->guest_fbo : s->fbo);

    int rc = 0;
    if (cmd_bytes > 0) {
        glclient_swap(*client);
        rc = nbtgl_run((volatile uint8_t *)(g_bar2 + SIM_GPU_GL_ARENA_OFF), cmd_bytes);
        glclient_swap(*client);
        if (rc != 0 && ++g_gl_refused <= 20u) {
            fprintf(stderr, "nbt-sim-gpu: surface %u: a batch of %u bytes was refused, what followed "
                    "in it is not drawn\n", sid, cmd_bytes);
        }
    }
    if (is_swap) {
        show_window(s);
        glFinish();
    }
    g_run_surf = NULL;
    g_active_fbo = 0;
    make_comp_current();

    if (out_res_bytes) {
        *out_res_bytes = (rc == 0) ? g_result_bytes : 0u;
    }
    return rc == 0 ? 0 : -EINVAL;
}

static int op_readback(uint32_t sid, uint32_t cpu_slot, uint32_t w, uint32_t h)
{
    struct HostGlSurface *s = find_gl_surf(sid);
    if (!s || cpu_slot >= SIM_GPU_CPU_SLOTS) {
        return -ENOENT;
    }
    size_t bytes = (size_t)w * (size_t)h * 4u;
    if (w == 0 || h == 0 || w > s->width || h > s->height || bytes > SIM_GPU_CPU_SLOT_SIZE) {
        return -EINVAL;
    }
    make_comp_current();
    glBindFramebuffer(GL_FRAMEBUFFER, s->fbo);
    glPixelStorei(GL_PACK_ALIGNMENT, 4);
    glReadPixels(0, 0, (GLsizei)w, (GLsizei)h, GL_RGBA, GL_UNSIGNED_BYTE,
                 g_bar2 + SIM_GPU_CPU_BASE_OFF + (size_t)cpu_slot * SIM_GPU_CPU_SLOT_SIZE);
    glBindFramebuffer(GL_FRAMEBUFFER, g_headless ? g_comp_fbo : 0);
    return 0;
}

static void composite_frame(void)
{
    make_comp_current();
    glBindFramebuffer(GL_FRAMEBUFFER, g_headless ? g_comp_fbo : 0);
    glViewport(0, 0, g_panel_w, g_panel_h);
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_SCISSOR_TEST);
    glDisable(GL_CULL_FACE);
    glClearColor(0.02f, 0.03f, 0.06f, 1.0f);
    glClear(GL_COLOR_BUFFER_BIT);

    if (g_hdr->magic == SIM_GPU_MAGIC) {
        uint32_t count = g_hdr->layer.order_count;
        if (count > SIM_GPU_MAX_SURFACES) {
            count = SIM_GPU_MAX_SURFACES;
        }
        glUseProgram(g_comp_prog);
        glUniform1i(g_u_tex, 0);
        glActiveTexture(GL_TEXTURE0);
        glEnableVertexAttribArray(0);
        glEnableVertexAttribArray(1);

        static const GLfloat uvs[8] = {
            0.0f, 0.0f,
            1.0f, 0.0f,
            0.0f, 1.0f,
            1.0f, 1.0f,
        };
        glVertexAttribPointer(1, 2, GL_FLOAT, GL_FALSE, 0, uvs);

        /* Layer order is front-to-back: draw order[count-1] down to order[0]. */
        for (int i = (int)count - 1; i >= 0; --i) {
            uint32_t sid = g_hdr->layer.order[i];
            const volatile SimGpuSurface *s = find_hdr_surface(sid);
            if (!s || !s->visible) {
                continue;
            }
            GLuint tex = 0;
            float swizzle = 0.0f;
            float flip_y = 0.0f;
            float has_alpha = (s->format == SIM_GPU_FMT_RGBA8888) ? 1.0f : 0.0f;

            if (s->kind == SIM_GPU_KIND_CPU && s->cpu_slot < SIM_GPU_CPU_SLOTS &&
                s->buf_w > 0 && s->buf_h > 0) {
                struct HostCpuTex *ct = get_cpu_tex(sid);
                if (!ct) {
                    continue;
                }
                glBindTexture(GL_TEXTURE_2D, ct->tex);
                if (ct->width != s->buf_w || ct->height != s->buf_h || ct->frame_seq != s->frame_seq) {
                    const uint8_t *px = g_bar2 + SIM_GPU_CPU_BASE_OFF +
                                        (size_t)s->cpu_slot * SIM_GPU_CPU_SLOT_SIZE;
                    glPixelStorei(GL_UNPACK_ALIGNMENT, 4);
                    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, (GLsizei)s->buf_w, (GLsizei)s->buf_h,
                                 0, GL_RGBA, GL_UNSIGNED_BYTE, px);
                    ct->width = s->buf_w;
                    ct->height = s->buf_h;
                    ct->frame_seq = s->frame_seq;
                }
                tex = ct->tex;
                swizzle = 1.0f;
                flip_y = 1.0f;
            } else if (s->kind == SIM_GPU_KIND_GL) {
                struct HostGlSurface *gs = find_gl_surf(sid);
                if (!gs) {
                    continue;
                }
                tex = gs->shown_tex;
                swizzle = 0.0f;
                flip_y = 0.0f;
            } else {
                continue;
            }

            float dx = (float)s->dst_x;
            float dy = (float)s->dst_y;
            float dw = s->dst_w > 0 ? (float)s->dst_w : (float)g_panel_w;
            float dh = s->dst_h > 0 ? (float)s->dst_h : (float)g_panel_h;
            float sx = (float)s->src_x;
            float sy = (float)s->src_y;
            float sw = s->src_w > 0 ? (float)s->src_w : (float)s->buf_w;
            float sh = s->src_h > 0 ? (float)s->src_h : (float)s->buf_h;

            float x0 = (dx / (float)g_panel_w) * 2.0f - 1.0f;
            float x1 = ((dx + dw) / (float)g_panel_w) * 2.0f - 1.0f;
            /* Top-left dst_y=0 maps to NDC y=+1; dst_y+dh maps to bottom NDC */
            float y_top = 1.0f - (dy / (float)g_panel_h) * 2.0f;
            float y_bot = 1.0f - ((dy + dh) / (float)g_panel_h) * 2.0f;

            GLfloat verts[8] = {
                x0, y_bot,
                x1, y_bot,
                x0, y_top,
                x1, y_top,
            };

            glBindTexture(GL_TEXTURE_2D, tex);
            glUniform1f(g_u_swizzle, swizzle);
            glUniform1f(g_u_flip_y, flip_y);
            glUniform1f(g_u_has_alpha, has_alpha);
            glUniform1f(g_u_opacity, 1.0f - (float)s->fade / 255.0f);
            glUniform4f(g_u_uv_rect,
                        sx / (float)s->buf_w, sy / (float)s->buf_h,
                        sw / (float)s->buf_w, sh / (float)s->buf_h);

            if (has_alpha > 0.5f || s->fade) {
                glEnable(GL_BLEND);
                glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);
            } else {
                glDisable(GL_BLEND);
            }
            glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, verts);
            glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
        }
        glDisable(GL_BLEND);
    }

    if (!g_headless && g_comp_surf != EGL_NO_SURFACE) {
        eglSwapBuffers(g_dpy, g_comp_surf);
    } else {
        glFinish();
    }
    g_host_frame_seq++;
    if (g_hdr) {
        g_hdr->host_frame_seq = g_host_frame_seq;
    }
}

/* --- the guest's GL state for a snapshot of the unit (gl_snapshot.h); the unit is stopped --- */

static const char kSnapMagic[8] = "NBTGLS2";

/* The compositor's copies of the CPU surfaces: made again from the shared memory. */
static void drop_cpu_texs(void)
{
    make_comp_current();
    for (int i = 0; i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        if (g_cpu_texs[i].used) glDeleteTextures(1, &g_cpu_texs[i].tex);
    }
    memset(g_cpu_texs, 0, sizeof(g_cpu_texs));
}

static int make_surf_current(const struct HostGlSurface *s)
{
    const EGLSurface surface = g_headless ? EGL_NO_SURFACE : g_comp_surf;
    return eglMakeCurrent(g_dpy, surface, surface, s->ctx) == EGL_TRUE ? 0 : -1;
}

static int gl_save(const char *path)
{
    char tmp[1088];
    snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    for (int i = 0; i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        if (g_gl_surfs[i].used && make_surf_current(&g_gl_surfs[i]) == 0) glFinish();
    }
    drop_cpu_texs();
    gzFile f = gzopen(tmp, "wb1");
    if (!f) return -1;
    const struct GlSnapOwn own = { g_comp_tex, g_comp_prog, g_comp_fbo };
    int rc = glsnap_put(f, kSnapMagic, sizeof(kSnapMagic)) || glsnap_put(f, &own, sizeof(own)) ||
             glsnap_save_shared(f, &own);
    for (int i = 0; rc == 0 && i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        rc = glsnap_put(f, &g_gl_surfs[i], sizeof(g_gl_surfs[i]));
        if (rc == 0 && g_gl_surfs[i].used) {
            rc = make_surf_current(&g_gl_surfs[i]) ||
                 glsnap_save_context(f, g_gl_surfs[i].fbo == g_comp_fbo ? 0 : g_comp_fbo);
        }
    }
    make_comp_current();
    if (gzclose(f) != Z_OK) rc = -1;
    if (rc == 0 && rename(tmp, path) != 0) rc = -1;
    if (rc != 0) unlink(tmp);
    return rc ? -1 : 0;
}

static int gl_load(const char *path)
{
    char magic[sizeof(kSnapMagic)];
    struct GlSnapOwn own;
    gzFile f = gzopen(path, "rb");
    if (!f) return -1;
    if (glsnap_get(f, magic, sizeof(magic)) || memcmp(magic, kSnapMagic, sizeof(magic)) ||
        glsnap_get(f, &own, sizeof(own)) || own.texture != g_comp_tex || own.program != g_comp_prog ||
        own.framebuffer != g_comp_fbo) {
        gzclose(f);
        return -1;
    }
    /* All contexts anew: a share group without a name given out yet. */
    eglMakeCurrent(g_dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
    for (int i = 0; i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        if (g_gl_surfs[i].used) eglDestroyContext(g_dpy, g_gl_surfs[i].ctx);
    }
    for (int i = 0; i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        drop_gl_client(&g_gl_surfs[i]); /* client arrays come with each draw */
    }
    memset(g_gl_surfs, 0, sizeof(g_gl_surfs));
    memset(g_cpu_texs, 0, sizeof(g_cpu_texs));
    eglDestroyContext(g_dpy, g_comp_ctx);
    if (create_comp_ctx() != 0 || init_compositor_resources() != 0) {
        gzclose(f);
        g_running = 0;
        return -1;
    }
    int rc = glsnap_load_shared(f);
    for (int i = 0; rc == 0 && i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        struct HostGlSurface s;
        rc = glsnap_get(f, &s, sizeof(s));
        if (rc != 0 || !s.used) continue;
        const EGLint ctx_attr[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
        s.ctx = eglCreateContext(g_dpy, g_cfg, g_comp_ctx, ctx_attr);
        if (s.ctx == EGL_NO_CONTEXT) {
            rc = -1;
            break;
        }
        g_gl_surfs[i] = s;
        rc = make_surf_current(&s) || glsnap_load_context(f);
    }
    make_comp_current();
    gzclose(f);
    g_host_frame_seq = g_hdr->host_frame_seq;
    composite_frame();
    return rc ? -1 : 0;
}

static void write_be32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)((v >> 24) & 0xffu);
    p[1] = (uint8_t)((v >> 16) & 0xffu);
    p[2] = (uint8_t)((v >> 8) & 0xffu);
    p[3] = (uint8_t)(v & 0xffu);
}

static void write_le16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v & 0xffu);
    p[1] = (uint8_t)((v >> 8) & 0xffu);
}

static void write_le32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v & 0xffu);
    p[1] = (uint8_t)((v >> 8) & 0xffu);
    p[2] = (uint8_t)((v >> 16) & 0xffu);
    p[3] = (uint8_t)((v >> 24) & 0xffu);
}

static int png_chunk(FILE *fp, const char type[4], const uint8_t *data, uint32_t len)
{
    uint8_t lenb[4], crcb[4];
    write_be32(lenb, len);
    uLong c = crc32(0L, Z_NULL, 0);
    c = crc32(c, (const Bytef *)type, 4);
    if (len > 0) {
        c = crc32(c, (const Bytef *)data, len);
    }
    write_be32(crcb, (uint32_t)c);
    if (fwrite(lenb, 1, 4, fp) != 4 || fwrite(type, 1, 4, fp) != 4) {
        return -1;
    }
    if (len > 0 && fwrite(data, 1, len, fp) != len) {
        return -1;
    }
    return fwrite(crcb, 1, 4, fp) == 4 ? 0 : -1;
}

static int write_png_rgba_topdown(const char *path, const uint8_t *rgba, uint32_t w, uint32_t h)
{
    size_t row_bytes = (size_t)w * 4u;
    size_t raw_len = (row_bytes + 1u) * (size_t)h;
    uint8_t *raw = (uint8_t *)malloc(raw_len);
    if (!raw) {
        return -1;
    }
    for (uint32_t y = 0; y < h; ++y) {
        raw[(size_t)y * (row_bytes + 1u)] = 0u; /* filter None */
        memcpy(raw + (size_t)y * (row_bytes + 1u) + 1u, rgba + (size_t)y * row_bytes, row_bytes);
    }
    uLongf zlen = compressBound((uLong)raw_len);
    uint8_t *zbuf = (uint8_t *)malloc(zlen);
    if (!zbuf) {
        free(raw);
        return -1;
    }
    int zrc = compress2(zbuf, &zlen, raw, (uLong)raw_len, 6);
    free(raw);
    if (zrc != Z_OK) {
        free(zbuf);
        return -1;
    }

    char tmp[1088];
    snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    FILE *fp = fopen(tmp, "wb");
    if (!fp) {
        free(zbuf);
        return -1;
    }
    static const uint8_t sig[8] = { 137, 80, 78, 71, 13, 10, 26, 10 };
    uint8_t ihdr[13];
    write_be32(ihdr + 0, w);
    write_be32(ihdr + 4, h);
    ihdr[8] = 8; /* bit depth */
    ihdr[9] = 6; /* RGBA */
    ihdr[10] = 0; ihdr[11] = 0; ihdr[12] = 0;

    int ok = (fwrite(sig, 1, 8, fp) == 8 &&
              png_chunk(fp, "IHDR", ihdr, sizeof(ihdr)) == 0 &&
              png_chunk(fp, "IDAT", zbuf, (uint32_t)zlen) == 0 &&
              png_chunk(fp, "IEND", NULL, 0) == 0);
    fclose(fp);
    free(zbuf);
    if (!ok || rename(tmp, path) != 0) {
        unlink(tmp);
        return -1;
    }
    return 0;
}

static int write_bmp_bgra_bottomup(const char *path, const uint8_t *rgba_bottomup,
                                   uint32_t w, uint32_t h)
{
    uint32_t row = w * 4u;
    uint32_t img_bytes = row * h;
    uint8_t hdr[54];
    memset(hdr, 0, sizeof(hdr));
    hdr[0] = 'B'; hdr[1] = 'M';
    write_le32(hdr + 2, 54u + img_bytes);
    write_le32(hdr + 10, 54u);
    write_le32(hdr + 14, 40u);
    write_le32(hdr + 18, w);
    write_le32(hdr + 22, h);
    write_le16(hdr + 26, 1u);
    write_le16(hdr + 28, 32u);
    write_le32(hdr + 34, img_bytes);

    char tmp[1088];
    snprintf(tmp, sizeof(tmp), "%s.tmp", path);
    FILE *fp = fopen(tmp, "wb");
    if (!fp) {
        return -1;
    }
    int ok = (fwrite(hdr, 1, 54, fp) == 54);
    uint8_t *line = (uint8_t *)malloc(row);
    if (!line) {
        fclose(fp);
        unlink(tmp);
        return -1;
    }
    for (uint32_t y = 0; ok && y < h; ++y) {
        const uint8_t *src = rgba_bottomup + (size_t)y * row;
        for (uint32_t x = 0; x < w; ++x) {
            line[x * 4u + 0u] = src[x * 4u + 2u];
            line[x * 4u + 1u] = src[x * 4u + 1u];
            line[x * 4u + 2u] = src[x * 4u + 0u];
            line[x * 4u + 3u] = src[x * 4u + 3u];
        }
        ok = (fwrite(line, 1, row, fp) == row);
    }
    free(line);
    fclose(fp);
    if (!ok || rename(tmp, path) != 0) {
        unlink(tmp);
        return -1;
    }
    return 0;
}


/* The unit's sound: read from the guest's ring at the sound card's pace (window) or
 * as it comes (headless, no device), counted for the control command "audio". */
static volatile SimAudioRing *g_audio;
static SDL_AudioDeviceID g_audio_dev;
static int g_audio_on = -1;              /* --audio on|off; default: on in a window */
static uint32_t g_audio_read;
static int g_audio_synced, g_audio_playing;
static volatile uint64_t g_audio_frames, g_audio_loud, g_audio_gaps;
static volatile int g_audio_peak;
#define AUDIO_PREFILL 4096u              /* 93 ms queued before playing */
#define AUDIO_MAX_AHEAD 16384u           /* 372 ms: beyond, the oldest is dropped */

/* Takes up to n frames into out (NULL: count only); returns the frames taken. */
static uint32_t audio_take(int16_t *out, uint32_t n, int paced)
{
    volatile SimAudioRing *a = g_audio;
    if (!a || a->magic != SIM_AUDIO_MAGIC || a->frames != SIM_AUDIO_FRAMES) return 0;
    uint32_t w = a->write_frames;
    __sync_synchronize();
    if (!g_audio_synced) {
        g_audio_read = w;
        g_audio_synced = 1;
    }
    uint32_t avail = w - g_audio_read;
    if (avail > SIM_AUDIO_FRAMES) {
        g_audio_read = w;
        avail = 0;
    }
    if (paced) {
        if (avail > AUDIO_MAX_AHEAD) {
            g_audio_read = w - AUDIO_PREFILL;
            avail = AUDIO_PREFILL;
        }
        if (!g_audio_playing) {
            if (avail < AUDIO_PREFILL && !(avail > 0 && a->inputs == 0)) return 0;
            g_audio_playing = 1;
        }
        if (avail < n) {
            g_audio_playing = 0;
            if (avail) g_audio_gaps++;
        }
    }
    if (avail > n) avail = n;
    int peak = g_audio_peak;
    uint64_t loud = 0;
    for (uint32_t i = 0; i < avail; i++) {
        uint32_t at = ((g_audio_read + i) % SIM_AUDIO_FRAMES) * 2;
        int16_t l = a->data[at], r = a->data[at + 1];
        int m = abs(l) > abs(r) ? abs(l) : abs(r);
        if (m > peak) peak = m;
        if (m > 64) loud++;
        if (out) {
            out[2 * i] = l;
            out[2 * i + 1] = r;
        }
    }
    g_audio_read += avail;
    a->read_frames = g_audio_read;
    g_audio_peak = peak;
    g_audio_frames += avail;
    g_audio_loud += loud;
    return avail;
}

static void SDLCALL audio_callback(void *user, Uint8 *stream, int len)
{
    (void)user;
    uint32_t n = (uint32_t)len / 4;
    uint32_t got = audio_take((int16_t *)stream, n, 1);
    if (got < n) memset(stream + got * 4, 0, (size_t)(n - got) * 4);
}

static void audio_open(void)
{
    g_audio = (volatile SimAudioRing *)(g_bar2 + SIM_AUDIO_OFF);
    if (g_audio_on < 0) g_audio_on = !g_headless;
    if (!g_audio_on) return;
    if (SDL_InitSubSystem(SDL_INIT_AUDIO) != 0) {
        fprintf(stderr, "nbt-sim-gpu: no sound (%s)\n", SDL_GetError());
        return;
    }
    SDL_AudioSpec want, have;
    memset(&want, 0, sizeof(want));
    want.freq = (int)SIM_AUDIO_RATE;
    want.format = AUDIO_S16SYS;
    want.channels = (Uint8)SIM_AUDIO_CHANNELS;
    want.samples = 512;
    want.callback = audio_callback;
    g_audio_dev = SDL_OpenAudioDevice(NULL, 0, &want, &have, 0);
    if (!g_audio_dev) {
        fprintf(stderr, "nbt-sim-gpu: no sound (%s)\n", SDL_GetError());
        return;
    }
    fprintf(stderr, "nbt-sim-gpu: sound on %s, %d Hz\n", SDL_GetCurrentAudioDriver(), have.freq);
    SDL_PauseAudioDevice(g_audio_dev, 0);
}

/* Without a sound card the ring is emptied as it fills. */
static void audio_drain(void)
{
    if (!g_audio_dev) audio_take(NULL, SIM_AUDIO_FRAMES, 0);
}

static void json_get_string(const char *json, const char *key, char *out, size_t out_sz)
{
    out[0] = '\0';
    char pat[64];
    snprintf(pat, sizeof(pat), "\"%s\"", key);
    const char *p = strstr(json, pat);
    if (!p) return;
    p += strlen(pat);
    while (*p == ' ' || *p == '\t' || *p == ':') p++;
    if (*p != '"') return;
    p++;
    size_t i = 0;
    while (*p && *p != '"' && i + 1 < out_sz) {
        if (*p == '\\' && p[1]) {
            /* \" \\ \/ as themselves; others (\n, \uXXXX) are not used here. */
            p++;
        }
        out[i++] = *p++;
    }
    out[i] = '\0';
}

static bool process_mailbox(void);

static void handle_ctrl_client(int cfd)
{
    char req[2048];
    ssize_t n = read(cfd, req, sizeof(req) - 1);
    if (n <= 0) {
        close(cfd);
        return;
    }
    req[n] = '\0';

    char cmd[64];
    json_get_string(req, "cmd", cmd, sizeof(cmd));
    char resp[4096];

    if (strcmp(cmd, "status") == 0) {
        char order_buf[256] = "[";
        size_t pos = 1;
        uint32_t cnt = (g_hdr->magic == SIM_GPU_MAGIC) ? g_hdr->layer.order_count : 0;
        if (cnt > SIM_GPU_MAX_SURFACES) cnt = SIM_GPU_MAX_SURFACES;
        for (uint32_t i = 0; i < cnt; ++i) {
            pos += (size_t)snprintf(order_buf + pos, sizeof(order_buf) - pos,
                                    "%s%u", i ? "," : "", g_hdr->layer.order[i]);
        }
        snprintf(order_buf + pos, sizeof(order_buf) - pos, "]");
        int gl_cnt = 0;
        for (int i = 0; i < (int)SIM_GPU_MAX_SURFACES; ++i) {
            if (g_gl_surfs[i].used) gl_cnt++;
        }
        snprintf(resp, sizeof(resp),
                 "{\"ok\":true,\"host_ready\":true,\"panel_w\":%d,\"panel_h\":%d,"
                 "\"frame_seq\":%u,\"headless\":%s,\"order\":%s,"
                 "\"gl_contexts\":%d,\"gl_refused\":%u,\"renderer\":\"%s\"}\n",
                 g_panel_w, g_panel_h, g_host_frame_seq,
                 g_headless ? "true" : "false", order_buf, gl_cnt, g_gl_refused, g_gl_renderer);
    } else if (strcmp(cmd, "audio") == 0) {
        volatile SimAudioRing *a = g_audio;
        int ok = a && a->magic == SIM_AUDIO_MAGIC;
        snprintf(resp, sizeof(resp),
                 "{\"ok\":true,\"ring\":%s,\"device\":\"%s\",\"frames\":%llu,"
                 "\"loud_frames\":%llu,\"peak\":%d,\"gaps\":%llu,\"inputs\":%u}\n",
                 ok ? "true" : "false", g_audio_dev ? SDL_GetCurrentAudioDriver() : "",
                 (unsigned long long)g_audio_frames, (unsigned long long)g_audio_loud,
                 g_audio_peak, (unsigned long long)g_audio_gaps, ok ? a->inputs : 0u);
        g_audio_peak = 0;
    } else if (strcmp(cmd, "screenshot") == 0) {
        char path[1024];
        json_get_string(req, "path", path, sizeof(path));
        if (!path[0]) {
            snprintf(resp, sizeof(resp), "{\"ok\":false,\"error\":\"missing path\"}\n");
        } else {
            composite_frame();
            size_t bytes = (size_t)g_panel_w * (size_t)g_panel_h * 4u;
            uint8_t *bottom = (uint8_t *)malloc(bytes);
            uint8_t *top = (uint8_t *)malloc(bytes);
            if (!bottom || !top) {
                free(bottom);
                free(top);
                snprintf(resp, sizeof(resp), "{\"ok\":false,\"error\":\"oom\"}\n");
            } else {
                glBindFramebuffer(GL_FRAMEBUFFER, g_headless ? g_comp_fbo : 0);
                glPixelStorei(GL_PACK_ALIGNMENT, 4);
                glReadPixels(0, 0, g_panel_w, g_panel_h, GL_RGBA, GL_UNSIGNED_BYTE, bottom);
                size_t row = (size_t)g_panel_w * 4u;
                uint64_t sum = 0;
                for (int y = 0; y < g_panel_h; ++y) {
                    memcpy(top + (size_t)y * row, bottom + (size_t)(g_panel_h - 1 - y) * row, row);
                }
                for (size_t i = 0; i < bytes; i += 4) {
                    sum += top[i] + top[i + 1] + top[i + 2];
                }
                size_t plen = strlen(path);
                int wrc = (plen > 4 && strcmp(path + plen - 4, ".bmp") == 0)
                    ? write_bmp_bgra_bottomup(path, bottom, (uint32_t)g_panel_w, (uint32_t)g_panel_h)
                    : write_png_rgba_topdown(path, top, (uint32_t)g_panel_w, (uint32_t)g_panel_h);
                const uint8_t *mid = top + (size_t)(g_panel_h / 2) * row + (size_t)(g_panel_w / 2) * 4u;
                const uint8_t *cor = top + 10u * row + 10u * 4u;
                if (wrc == 0) {
                    snprintf(resp, sizeof(resp),
                             "{\"ok\":true,\"path\":\"%s\",\"width\":%d,\"height\":%d,"
                             "\"non_blank\":%s,\"center\":[%u,%u,%u,%u],\"corner\":[%u,%u,%u,%u]}\n",
                             path, g_panel_w, g_panel_h, sum > 0 ? "true" : "false",
                             mid[0], mid[1], mid[2], mid[3],
                             cor[0], cor[1], cor[2], cor[3]);
                } else {
                    snprintf(resp, sizeof(resp), "{\"ok\":false,\"error\":\"write failed\"}\n");
                }
                free(bottom);
                free(top);
            }
        }
    } else if (strcmp(cmd, "gl_save") == 0 || strcmp(cmd, "gl_load") == 0) {
        char path[1024];
        json_get_string(req, "path", path, sizeof(path));
        if (cmd[3] == 's') {
            process_mailbox(); /* what the unit asked for before it was stopped */
        } else {
            g_held = 0;
        }
        if ((cmd[3] == 's' ? gl_save(path) : gl_load(path)) == 0) {
            snprintf(resp, sizeof(resp), "{\"ok\":true}\n");
        } else {
            fprintf(stderr, "nbt-sim-gpu: %s %s: %s\n", cmd, path, glsnap_error());
            snprintf(resp, sizeof(resp), "{\"ok\":false,\"error\":\"%s\"}\n",
                     glsnap_error()[0] ? glsnap_error() : "the file cannot be used");
        }
    } else if (strcmp(cmd, "gl_hold") == 0 || strcmp(cmd, "gl_release") == 0) {
        /* The unit's requests wait from before its memory is replaced until gl_load. */
        g_held = cmd[3] == 'h';
        snprintf(resp, sizeof(resp), "{\"ok\":true}\n");
    } else if (strcmp(cmd, "events") == 0) {
        size_t pos = (size_t)snprintf(resp, sizeof(resp), "{\"ok\":true,\"events\":[");
        int i = 0;
        for (; i < g_events_n; ++i) {
            char esc[2100];
            size_t e = 0;
            for (const char *c = g_events[i]; *c && e + 7 < sizeof esc; ++c) {
                if (*c == '"' || *c == '\\') {
                    esc[e++] = '\\';
                    esc[e++] = *c;
                } else if ((unsigned char)*c < 0x20) {
                    e += (size_t)snprintf(esc + e, sizeof esc - e, "\\u%04x", (unsigned char)*c);
                } else {
                    esc[e++] = *c;
                }
            }
            esc[e] = '\0';
            if (pos + e + 8 >= sizeof(resp)) {
                break; /* the rest on the next call */
            }
            pos += (size_t)snprintf(resp + pos, sizeof(resp) - pos, "%s\"%s\"", i ? "," : "", esc);
        }
        snprintf(resp + pos, sizeof(resp) - pos, "]}\n");
        memmove(g_events, g_events + i, (size_t)(g_events_n - i) * sizeof g_events[0]);
        g_events_n -= i;
    } else if (strcmp(cmd, "input") == 0) {
        /* As if from the window: for tests and scripts. */
        char event[1024];
        json_get_string(req, "event", event, sizeof(event));
        push_event(event);
        snprintf(resp, sizeof(resp), "{\"ok\":true}\n");
    } else if (strcmp(cmd, "title") == 0) {
        char text[256];
        json_get_string(req, "text", text, sizeof(text));
        if (g_sdl_win) {
            SDL_SetWindowTitle(g_sdl_win, text);
        }
        snprintf(resp, sizeof(resp), "{\"ok\":true}\n");
    } else if (strcmp(cmd, "quit") == 0) {
        g_running = 0;
        snprintf(resp, sizeof(resp), "{\"ok\":true}\n");
    } else {
        snprintf(resp, sizeof(resp), "{\"ok\":false,\"error\":\"unknown cmd\"}\n");
    }

    ssize_t wr = write(cfd, resp, strlen(resp));
    (void)wr;
    close(cfd);
}

static int open_ctrl_socket(const char *path)
{
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        perror("nbt-sim-gpu: socket");
        return -1;
    }
    unlink(path);
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (strlen(path) >= sizeof(addr.sun_path)) {
        fprintf(stderr, "nbt-sim-gpu: ctrl socket path too long\n");
        close(fd);
        return -1;
    }
    strncpy(addr.sun_path, path, sizeof(addr.sun_path) - 1);
    if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0 || listen(fd, 8) != 0) {
        perror("nbt-sim-gpu: bind/listen");
        close(fd);
        return -1;
    }
    return fd;
}

static uint64_t mono_us(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000u + (uint64_t)t.tv_nsec / 1000u;
}

/* Carries out the unit's next command. Returns whether there was one. */
static bool process_mailbox(void)
{
    if (g_held) {
        return false;
    }
    volatile SimGpuMailbox *mb = &g_hdr->mailbox;
    uint32_t req = mb->req_seq;
    uint32_t ack = mb->ack_seq;
    if (req == ack) {
        return false;
    }
    __sync_synchronize();
    uint32_t op = mb->op;
    uint32_t a0 = mb->arg0, a1 = mb->arg1, a2 = mb->arg2, a3 = mb->arg3;
    int rc = 0;
    uint32_t res = 0;

    switch (op) {
    case SIM_GPU_OP_GL_CREATE_CTX:
        rc = op_gl_create_ctx(a0, a1, a2, a3);
        break;
    case SIM_GPU_OP_GL_DESTROY_CTX:
        rc = op_gl_destroy_ctx(a0);
        break;
    case SIM_GPU_OP_GL_RUN:
        rc = op_gl_run(a0, a1, 0, &res);
        break;
    case SIM_GPU_OP_GL_SWAP:
        rc = op_gl_run(a0, a1, 1, &res);
        composite_frame();
        break;
    case SIM_GPU_OP_COMPOSITE:
        composite_frame();
        break;
    case SIM_GPU_OP_READBACK:
        rc = op_readback(a0, a1, a2, a3);
        break;
    default:
        rc = -ENOSYS;
        break;
    }

    mb->status = rc;
    mb->result = res;
    __sync_synchronize();
    mb->ack_seq = req;
    __sync_synchronize();
    return true;
}

int main(int argc, char **argv)
{
    /* Mesa's AMD driver with its worker threads: NBT's iDrive made it read freed memory about once in
     * 13 openings of the manager, and it ended this program (GPU page fault; none in 60 without). */
    setenv("GALLIUM_THREAD", "0", 0);
    setenv("mesa_glthread", "false", 0);
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--shm") == 0 && i + 1 < argc) {
            g_shm_path = argv[++i];
        } else if (strcmp(argv[i], "--ctrl") == 0 && i + 1 < argc) {
            g_ctrl_path = argv[++i];
        } else if (strcmp(argv[i], "--headless") == 0) {
            g_headless = 1;
        } else if (strcmp(argv[i], "--window") == 0) {
            g_headless = 0;
        } else if (strcmp(argv[i], "--width") == 0 && i + 1 < argc) {
            g_panel_w = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--height") == 0 && i + 1 < argc) {
            g_panel_h = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--title") == 0 && i + 1 < argc) {
            g_title = argv[++i];
        } else if (strcmp(argv[i], "--audio") == 0 && i + 1 < argc) {
            g_audio_on = strcmp(argv[++i], "off") != 0;
        }
    }
    if (!g_shm_path || !g_ctrl_path) {
        fprintf(stderr, "Usage: nbt-sim-gpu --shm <ivshmem.bin> --ctrl <sock> [--headless|--window] [--width W --height H] [--title T] [--audio on|off]\n");
        return 2;
    }

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGPIPE, SIG_IGN);

    int shm_fd = open(g_shm_path, O_RDWR | O_CREAT, 0600);
    if (shm_fd < 0) {
        perror("nbt-sim-gpu: open shm");
        return 1;
    }
    struct stat st;
    if (fstat(shm_fd, &st) != 0) {
        perror("nbt-sim-gpu: fstat shm");
        close(shm_fd);
        return 1;
    }
    if ((size_t)st.st_size < g_bar2_size) {
        if (ftruncate(shm_fd, (off_t)g_bar2_size) != 0) {
            perror("nbt-sim-gpu: ftruncate shm");
            close(shm_fd);
            return 1;
        }
    }
    g_bar2 = (uint8_t *)mmap(NULL, g_bar2_size, PROT_READ | PROT_WRITE, MAP_SHARED, shm_fd, 0);
    close(shm_fd);
    if (g_bar2 == MAP_FAILED) {
        perror("nbt-sim-gpu: mmap shm");
        return 1;
    }
    g_hdr = (volatile SimGpuHeader *)(g_bar2 + SIM_GPU_HDR_OFF);

    if (init_egl() != 0) {
        return 1;
    }
    g_ctrl_fd = open_ctrl_socket(g_ctrl_path);
    if (g_ctrl_fd < 0) {
        return 1;
    }
    audio_open();

    /* The panel is this compositor's: the guest's display server takes it from
     * here, also over a file left by a run with another size. */
    g_hdr->panel_w = (uint32_t)g_panel_w;
    g_hdr->panel_h = (uint32_t)g_panel_h;
    if (g_hdr->magic != SIM_GPU_MAGIC) {
        g_hdr->mailbox.ack_seq = g_hdr->mailbox.req_seq;
    }
    __sync_synchronize();
    g_hdr->host_ready = SIM_GPU_HOST_MAGIC;
    __sync_synchronize();
    composite_frame();

    while (g_running) {
        /* A program that asks one thing asks the next right after: stay a moment for it
         * instead of sleeping, but not so long that the window waits. */
        if (process_mailbox()) {
            uint64_t began = mono_us(), last = began, now = began;
            while (now - last < 300 && now - began < 5000) {
                bool did = process_mailbox();
                now = mono_us();
                last = did ? now : last;
            }
        }
        audio_drain();
        if (!g_headless) {
            SDL_Event ev;
            while (SDL_PollEvent(&ev)) {
                window_event(&ev);
            }
            if (g_redraw && !g_held) {
                g_redraw = false;
                composite_frame();
            }
        }
        fd_set rfds;
        FD_ZERO(&rfds);
        FD_SET(g_ctrl_fd, &rfds);
        struct timeval tv = { 0, 500 }; /* 0.5 ms backoff */
        int ready = select(g_ctrl_fd + 1, &rfds, NULL, NULL, &tv);
        if (ready > 0 && FD_ISSET(g_ctrl_fd, &rfds)) {
            int cfd = accept(g_ctrl_fd, NULL, NULL);
            if (cfd >= 0) {
                handle_ctrl_client(cfd);
            }
        }
    }

    g_hdr->host_ready = 0;
    __sync_synchronize();
    if (g_audio_dev) SDL_CloseAudioDevice(g_audio_dev);
    close(g_ctrl_fd);
    unlink(g_ctrl_path);

    for (int i = 0; i < (int)SIM_GPU_MAX_SURFACES; ++i) {
        if (g_gl_surfs[i].used) {
            op_gl_destroy_ctx(g_gl_surfs[i].surface_id);
        }
        if (g_cpu_texs[i].used) {
            glDeleteTextures(1, &g_cpu_texs[i].tex);
            g_cpu_texs[i].used = 0;
        }
    }
    if (g_comp_fbo) glDeleteFramebuffers(1, &g_comp_fbo);
    if (g_comp_tex) glDeleteTextures(1, &g_comp_tex);
    if (g_comp_prog) glDeleteProgram(g_comp_prog);
    if (g_dpy != EGL_NO_DISPLAY) {
        eglMakeCurrent(g_dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        if (g_comp_ctx != EGL_NO_CONTEXT) eglDestroyContext(g_dpy, g_comp_ctx);
        if (g_comp_surf != EGL_NO_SURFACE) eglDestroySurface(g_dpy, g_comp_surf);
        eglTerminate(g_dpy);
    }
    if (g_sdl_win) {
        SDL_DestroyWindow(g_sdl_win);
        SDL_Quit();
    }
    munmap(g_bar2, g_bar2_size);
    return 0;
}
