/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Draws on the EntryNav2 the way iDrive does: a Wayland window shown through the unit's
 * LayerManager, GLES 2 in it. Red, green, blue and white quarters, the last one blended.
 *   gl-smoke [seconds]
 */
#include <EGL/egl.h>
#include <GLES2/gl2.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

struct wl_proxy;
struct wl_interface;
extern const struct wl_interface wl_registry_interface, wl_compositor_interface, wl_surface_interface;
extern struct wl_proxy *wl_proxy_marshal_constructor(struct wl_proxy *, uint32_t, const struct wl_interface *, ...);
extern int wl_proxy_add_listener(struct wl_proxy *, void (**)(void), void *);
extern void *wl_display_connect(const char *);
extern int wl_display_roundtrip(void *);
extern int wl_display_dispatch_pending(void *);
extern void *wl_egl_window_create(struct wl_proxy *, int, int);

/* GENIVI's LayerManager client API (ilm_client.h, ilm_control.h). */
extern int ilm_initWithNativedisplay(void *);
extern int ilm_surfaceCreate(void *, int, int, int, unsigned int *);
extern int ilm_layerCreateWithDimension(unsigned int *, unsigned int, unsigned int);
extern int ilm_layerRemove(unsigned int);
extern int ilm_layerAddSurface(unsigned int, unsigned int);
extern int ilm_layerSetVisibility(unsigned int, int);
extern int ilm_surfaceSetVisibility(unsigned int, int);
extern int ilm_surfaceSetSourceRectangle(unsigned int, unsigned int, unsigned int, unsigned int, unsigned int);
extern int ilm_surfaceSetDestinationRectangle(unsigned int, unsigned int, unsigned int, unsigned int, unsigned int);
extern int ilm_displaySetRenderOrder(unsigned int, unsigned int *, unsigned int);
extern int ilm_getScreenIDs(unsigned int *, unsigned int **);
extern int ilm_commitChanges(void);

static struct wl_proxy *g_compositor;

static void on_global(void *d, struct wl_proxy *r, uint32_t name, const char *interface, uint32_t version)
{
    (void)d; (void)version;
    if (strcmp(interface, "wl_compositor") == 0) {
        g_compositor = wl_proxy_marshal_constructor(r, 0, &wl_compositor_interface, name, interface, 1u, NULL);
    }
}

static void on_remove(void *d, struct wl_proxy *r, uint32_t name) { (void)d; (void)r; (void)name; }

static void check(const char *what, int rc)
{
    if (rc != 0) {
        printf("gl-smoke: %s failed: %d\n", what, rc);
        exit(1);
    }
}

static GLuint shader(GLenum kind, const char *text)
{
    GLuint s = glCreateShader(kind);
    glShaderSource(s, 1, &text, NULL);
    glCompileShader(s);
    return s;
}

int main(int argc, char **argv)
{
    static const struct { void *a, *b; } events = {(void *)on_global, (void *)on_remove};
    const int seconds = argc > 1 ? atoi(argv[1]) : 5;
    int w = 1280, h = 480;
    const char *panel = getenv("NBT_SIM_PANEL");
    if (panel) {
        sscanf(panel, "%dx%d", &w, &h);
    }

    void *display = wl_display_connect(NULL);
    check("wl_display_connect", !display);
    struct wl_proxy *registry = wl_proxy_marshal_constructor(display, 1, &wl_registry_interface, NULL);
    wl_proxy_add_listener(registry, (void (**)(void))&events, NULL);
    wl_display_roundtrip(display);
    check("wl_compositor", !g_compositor);
    struct wl_proxy *surface = wl_proxy_marshal_constructor(g_compositor, 0, &wl_surface_interface, NULL);
    void *window = wl_egl_window_create(surface, w, h);

    EGLDisplay dpy = eglGetDisplay((EGLNativeDisplayType)display);
    const EGLint want[] = {EGL_RED_SIZE, 8, EGL_ALPHA_SIZE, 8, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT, EGL_NONE};
    const EGLint es2[] = {EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE};
    EGLConfig config;
    EGLint n = 0;
    check("eglInitialize", !eglInitialize(dpy, NULL, NULL));
    check("eglChooseConfig", !eglChooseConfig(dpy, want, &config, 1, &n) || n < 1);
    EGLSurface egl = eglCreateWindowSurface(dpy, config, (EGLNativeWindowType)window, NULL);
    check("eglCreateWindowSurface", egl == EGL_NO_SURFACE);
    EGLContext context = eglCreateContext(dpy, config, EGL_NO_CONTEXT, es2);
    check("eglMakeCurrent", !eglMakeCurrent(dpy, egl, egl, context));

    unsigned int sid = 4711, lid = 4712, screens = 0, *screen = NULL;
    check("ilm_init", ilm_initWithNativedisplay(display));
    check("ilm_surfaceCreate", ilm_surfaceCreate(surface, w, h, 0, &sid));
    check("ilm_layerCreate", ilm_layerCreateWithDimension(&lid, w, h));
    check("ilm_commitChanges", ilm_commitChanges());
    ilm_layerAddSurface(lid, sid);
    ilm_layerSetVisibility(lid, 1);
    ilm_surfaceSetSourceRectangle(sid, 0, 0, w, h);
    ilm_surfaceSetDestinationRectangle(sid, 0, 0, w, h);
    ilm_surfaceSetVisibility(sid, 1);
    check("ilm_getScreenIDs", ilm_getScreenIDs(&screens, &screen));
    printf("gl-smoke: %u screen(s), the first is %u\n", screens, screens ? screen[0] : 0);
    check("ilm_displaySetRenderOrder", ilm_displaySetRenderOrder(screen[0], &lid, 1));
    check("ilm_commitChanges", ilm_commitChanges());

    GLuint program = glCreateProgram();
    glAttachShader(program, shader(GL_VERTEX_SHADER,
        "attribute vec2 p; uniform vec2 at; void main() { gl_Position = vec4(p + at, 0.0, 1.0); }"));
    glAttachShader(program, shader(GL_FRAGMENT_SHADER,
        "precision mediump float; uniform vec4 c; void main() { gl_FragColor = c; }"));
    glBindAttribLocation(program, 0, "p");
    glLinkProgram(program);
    GLint ok = 0;
    glGetProgramiv(program, GL_LINK_STATUS, &ok);
    check("glLinkProgram", !ok);
    glUseProgram(program);
    static const GLfloat quad[] = {0, 0, 1, 0, 0, 1, 1, 1};
    static const GLfloat quarter[4][6] = {
        {-1, 0, 1, 0, 0, 1}, {0, 0, 0, 1, 0, 1}, {-1, -1, 0, 0, 1, 1}, {0, -1, 1, 1, 1, 0.5f}};
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, quad);
    glEnableVertexAttribArray(0);
    glEnable(GL_BLEND);
    glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA);

    const GLint at = glGetUniformLocation(program, "at"), colour = glGetUniformLocation(program, "c");
    struct timespec t0, t;
    unsigned int frames = 0;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    for (int i = 0; i < 100; ++i) {
        GLint name;
        glGetIntegerv(GL_CURRENT_PROGRAM, &name);
    }
    clock_gettime(CLOCK_MONOTONIC, &t);
    printf("gl-smoke: a question to the PC takes %.2f ms\n",
           ((double)(t.tv_sec - t0.tv_sec) * 1e3 + (double)(t.tv_nsec - t0.tv_nsec) / 1e6) / 100);
    clock_gettime(CLOCK_MONOTONIC, &t0);
    do {
        glClearColor(0, 0, 0, 1);
        glClear(GL_COLOR_BUFFER_BIT);
        for (int i = 0; i < 4; ++i) {
            glUniform2f(at, quarter[i][0], quarter[i][1]);
            glUniform4fv(colour, 1, &quarter[i][2]);
            glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
        }
        check("eglSwapBuffers", !eglSwapBuffers(dpy, egl));
        wl_display_dispatch_pending(display);
        ++frames;
        clock_gettime(CLOCK_MONOTONIC, &t);
    } while (t.tv_sec - t0.tv_sec < seconds);
    ilm_layerRemove(lid);
    ilm_commitChanges();
    printf("gl-smoke: %u frames in %d s\n", frames, seconds);
    return 0;
}
