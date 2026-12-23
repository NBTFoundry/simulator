/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room guest EGL + GLES 2.0 smoke test (`gl-smoke`).
 * Draws a bright orange centered quad on a dark navy background onto surface
 * 1291 (0x50b), verifies glReadPixels, and optionally holds the surface live
 * so the host compositor can take a PNG screenshot.
 */
#include <EGL/egl.h>
#include <GLES2/gl2.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef struct _screen_context *screen_context_t;
typedef struct _screen_window *screen_window_t;

enum {
    SCREEN_APPLICATION_CONTEXT = 0,
    SCREEN_APPLICATION_WINDOW = 0,
    SCREEN_PROPERTY_BUFFER_SIZE = 5,
    SCREEN_PROPERTY_FORMAT = 14,
    SCREEN_PROPERTY_ID_STRING = 20,
    SCREEN_PROPERTY_SIZE = 40,
    SCREEN_PROPERTY_USAGE = 48,
    SCREEN_USAGE_OPENGL_ES2 = (1 << 5),
    SCREEN_FORMAT_RGBA8888 = 8
};

extern int screen_create_context(screen_context_t *ctx, int flags);
extern int screen_destroy_context(screen_context_t ctx);
extern int screen_create_window_type(screen_window_t *win, screen_context_t ctx, int type);
extern int screen_destroy_window(screen_window_t win);
extern int screen_set_window_property_iv(screen_window_t win, int pname, const int *param);
extern int screen_set_window_property_cv(screen_window_t win, int pname, int len, const char *param);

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
        fprintf(stderr, "gl-smoke: shader compile failed: %s\n", log);
        glDeleteShader(sh);
        return 0;
    }
    return sh;
}

int main(int argc, char **argv)
{
    int surface_id = 1291;
    int hold_sec = 0;
    int show_layer = 0;
    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--surface") == 0 && i + 1 < argc) {
            surface_id = (int)strtol(argv[++i], NULL, 0);
        } else if (strcmp(argv[i], "--hold") == 0 && i + 1 < argc) {
            hold_sec = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--show") == 0) {
            show_layer = 1;
        }
    }

    const int w = 1440, h = 540;
    screen_context_t sctx = NULL;
    screen_window_t swin = NULL;
    if (screen_create_context(&sctx, SCREEN_APPLICATION_CONTEXT) != 0 ||
        screen_create_window_type(&swin, sctx, SCREEN_APPLICATION_WINDOW) != 0) {
        fprintf(stderr, "gl-smoke: screen init failed\n");
        return 1;
    }
    char idstr[16];
    snprintf(idstr, sizeof(idstr), "%d", surface_id);
    int usage = SCREEN_USAGE_OPENGL_ES2;
    int fmt = SCREEN_FORMAT_RGBA8888;
    int sz[2] = { w, h };
    screen_set_window_property_cv(swin, SCREEN_PROPERTY_ID_STRING, (int)strlen(idstr), idstr);
    screen_set_window_property_iv(swin, SCREEN_PROPERTY_USAGE, &usage);
    screen_set_window_property_iv(swin, SCREEN_PROPERTY_FORMAT, &fmt);
    screen_set_window_property_iv(swin, SCREEN_PROPERTY_SIZE, sz);
    screen_set_window_property_iv(swin, SCREEN_PROPERTY_BUFFER_SIZE, sz);

    EGLDisplay dpy = eglGetDisplay(EGL_DEFAULT_DISPLAY);
    EGLint maj = 0, min = 0;
    if (dpy == EGL_NO_DISPLAY || !eglInitialize(dpy, &maj, &min) || !eglBindAPI(EGL_OPENGL_ES_API)) {
        fprintf(stderr, "gl-smoke: EGL init failed\n");
        return 1;
    }
    const EGLint cfg_attr[] = {
        EGL_SURFACE_TYPE, EGL_WINDOW_BIT,
        EGL_RENDERABLE_TYPE, EGL_OPENGL_ES2_BIT,
        EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_ALPHA_SIZE, 8,
        EGL_NONE
    };
    EGLConfig cfg = NULL;
    EGLint ncfg = 0;
    if (!eglChooseConfig(dpy, cfg_attr, &cfg, 1, &ncfg) || ncfg < 1) {
        fprintf(stderr, "gl-smoke: eglChooseConfig failed\n");
        return 1;
    }
    EGLSurface esurf = eglCreateWindowSurface(dpy, cfg, (EGLNativeWindowType)swin, NULL);
    const EGLint ctx_attr[] = { EGL_CONTEXT_CLIENT_VERSION, 2, EGL_NONE };
    EGLContext ectx = eglCreateContext(dpy, cfg, EGL_NO_CONTEXT, ctx_attr);
    if (esurf == EGL_NO_SURFACE || ectx == EGL_NO_CONTEXT || !eglMakeCurrent(dpy, esurf, esurf, ectx)) {
        fprintf(stderr, "gl-smoke: EGL surface/context failed (err=0x%x)\n", eglGetError());
        return 1;
    }

    const char *vsrc =
        "attribute vec2 a_pos;\n"
        "void main() { gl_Position = vec4(a_pos, 0.0, 1.0); }\n";
    const char *fsrc =
        "precision mediump float;\n"
        "uniform vec4 u_color;\n"
        "void main() { gl_FragColor = u_color; }\n";
    GLuint vs = compile_shader(GL_VERTEX_SHADER, vsrc);
    GLuint fs = compile_shader(GL_FRAGMENT_SHADER, fsrc);
    if (!vs || !fs) {
        return 1;
    }
    GLuint prog = glCreateProgram();
    glAttachShader(prog, vs);
    glAttachShader(prog, fs);
    glBindAttribLocation(prog, 0, "a_pos");
    glLinkProgram(prog);
    GLint linked = 0;
    glGetProgramiv(prog, GL_LINK_STATUS, &linked);
    if (!linked) {
        fprintf(stderr, "gl-smoke: link failed\n");
        return 1;
    }

    glViewport(0, 0, w, h);
    glClearColor(0.04f, 0.08f, 0.20f, 1.0f);
    glClear(GL_COLOR_BUFFER_BIT);
    glUseProgram(prog);
    GLint u_color = glGetUniformLocation(prog, "u_color");
    glUniform4f(u_color, 1.0f, 0.45f, 0.05f, 1.0f);

    static const GLfloat quad[] = {
        -0.5f, -0.5f,
         0.5f, -0.5f,
        -0.5f,  0.5f,
         0.5f,  0.5f,
    };
    glEnableVertexAttribArray(0);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, quad);
    glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);

    uint8_t center[4] = {0}, corner[4] = {0};
    glReadPixels(w / 2, h / 2, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, center);
    glReadPixels(10, 10, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, corner);
    eglSwapBuffers(dpy, esurf);

    if (show_layer) {
        char cmd[256];
        snprintf(cmd, sizeof(cmd),
                 "/opt/sys/bin/LayerManagerControl set layer 0x80000000 render order 0x%x && "
                 "/opt/sys/bin/LayerManagerControl set surface %d visibility 1",
                 (unsigned)surface_id, surface_id);
        (void)system(cmd);
    }

    /* The next frame, begun and never finished: it must not come to the screen. */
    uint8_t begun[4] = {0};
    glClearColor(1.0f, 0.0f, 0.0f, 1.0f);
    glClear(GL_COLOR_BUFFER_BIT);
    glReadPixels(10, 10, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, begun);
    printf("gl-smoke: an unfinished frame of %u,%u,%u is drawn\n", begun[0], begun[1], begun[2]);

    int center_ok = (center[0] > 200 && center[1] > 80 && center[1] < 160 && center[2] < 60);
    int corner_ok = (corner[0] < 40 && corner[1] < 50 && corner[2] > 30 && corner[2] < 90);
    printf("GL_SMOKE: %s r=%u g=%u b=%u corner=%u,%u,%u renderer=%s\n",
           (center_ok && corner_ok) ? "PASS" : "FAIL",
           center[0], center[1], center[2],
           corner[0], corner[1], corner[2],
           (const char *)glGetString(GL_RENDERER));
    fflush(stdout);

    if (hold_sec > 0) {
        sleep((unsigned)hold_sec);
    }

    glDeleteProgram(prog);
    glDeleteShader(vs);
    glDeleteShader(fs);
    eglMakeCurrent(dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
    eglDestroyContext(dpy, ectx);
    eglDestroySurface(dpy, esurf);
    eglTerminate(dpy);
    screen_destroy_window(swin);
    screen_destroy_context(sctx);
    return (center_ok && corner_ok) ? 0 : 1;
}
