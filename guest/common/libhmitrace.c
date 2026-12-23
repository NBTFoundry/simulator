/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Debugging aid for the unit's own iDrive (HmiMain3D), preloaded by `sim-hmi`:
 * one text file, /tmp/hmi-trace.log, with
 *
 *   T/W/E [scope] text   iDrive's own trace. On a unit it goes to the trace agent
 *                        (/dev/BMWOTFagent) through OTF_trace(), OTF_warning() and
 *                        OTF_error(); here those calls are taken before the
 *                        unit's client library and written as text.
 *   sys ...              a file, folder, shared memory object or library iDrive
 *                        asked for and did not get, and its window and EGL set-up
 *   FAULT ...            a crash: signal, address, registers, code addresses on
 *                        the stack (iDrive is linked at fixed addresses)
 *   exit ...             how the process ended
 *
 * /tmp/hmi-context holds only iDrive's last "GraphicalContext: StateID=..., FocusIndex=...,
 * ListIndex=..." line: where its focus is, for a test that moves it.
 * NBT_SIM_HMI_TRACE_MASK=<bits> turns trace levels on for every scope (0xff: all;
 * 4 is the level OTF_trace() writes, 16 errors, 32 warnings).
 * NBT_SIM_HMI_TRACE_STACK=<text> adds, after each trace line that holds the text,
 * the code addresses on the stack: who wrote it.
 *
 * The four trace entry points and the scope constructor are named as the unit's
 * client library exports them; their arguments were read from how it uses them.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/storage.h>
#include <ucontext.h>
#include <unistd.h>

#define TRACE_FILE "/tmp/hmi-trace.log"
#define CONTEXT_FILE "/tmp/hmi-context"
#define CONTEXT_TEXT "GraphicalContext: StateID="
#define NEXT(name) dlsym(RTLD_NEXT, name)
#define RA __builtin_return_address(0)
#define SYS_LINES_MAX 4000u

static int g_fd = -2;
static unsigned g_sys_lines = 0;

static void put(const char *line, int n)
{
    if (g_fd == -2) {
        int (*ropen)(const char *, int, ...) = NEXT("open");
        g_fd = ropen(TRACE_FILE, O_WRONLY | O_CREAT | O_APPEND, 0644);
    }
    if (g_fd >= 0 && n > 0) {
        (void)write(g_fd, line, (size_t)n);
    }
}

static void line(const char *fmt, ...)
{
    char t[420];
    va_list ap;
    int n;
    va_start(ap, fmt);
    n = vsnprintf(t, sizeof(t) - 1, fmt, ap);
    va_end(ap);
    if (n > (int)sizeof(t) - 2) {
        n = (int)sizeof(t) - 2;
    }
    t[n++] = '\n';
    put(t, n);
}

/* A lookup that failed, a set-up call: kept to a number of lines. */
static void sys(const char *fmt, ...)
{
    char t[420];
    va_list ap;
    int n;
    if (g_sys_lines >= SYS_LINES_MAX) {
        return;
    }
    ++g_sys_lines;
    memcpy(t, "sys ", 4);
    va_start(ap, fmt);
    n = 4 + vsnprintf(t + 4, sizeof(t) - 5, fmt, ap);
    va_end(ap);
    if (n > (int)sizeof(t) - 2) {
        n = (int)sizeof(t) - 2;
    }
    t[n++] = '\n';
    put(t, n);
}

/* --- iDrive's trace --- */

#define SCOPES 16384u
static struct {
    const void *scope;
    const char *name;
} g_scope[SCOPES];

static const char *scope_name(const void *scope)
{
    uint32_t h = (uint32_t)(((uintptr_t)scope) >> 2) % SCOPES;
    for (uint32_t i = 0; i < 64u; ++i) {
        uint32_t k = (h + i) % SCOPES;
        if (g_scope[k].scope == scope) {
            return g_scope[k].name;
        }
        if (!g_scope[k].scope) {
            break;
        }
    }
    return "?";
}

/* OTF_CppScopeEntry::OTF_CppScopeEntry(const char *name, unsigned char levels) */
void _ZN17OTF_CppScopeEntryC1EPKch(void *self, const char *name, unsigned char levels)
{
    static void (*real)(void *, const char *, unsigned char);
    static int mask = -2;
    uint32_t h = (uint32_t)(((uintptr_t)self) >> 2) % SCOPES;

    if (!real) {
        real = NEXT("_ZN17OTF_CppScopeEntryC1EPKch");
    }
    if (mask == -2) {
        const char *e = getenv("NBT_SIM_HMI_TRACE_MASK");
        mask = e ? (int)strtol(e, NULL, 0) : -1;
    }
    for (uint32_t i = 0; i < 64u; ++i) {
        uint32_t k = (h + i) % SCOPES;
        if (!g_scope[k].scope || g_scope[k].scope == self) {
            g_scope[k].scope = self;
            g_scope[k].name = name;
            break;
        }
    }
    if (real) {
        real(self, name, mask >= 0 ? (unsigned char)mask : levels);
    }
}

/* Code addresses on the stack above `from` (who called, roughly). The scan ends at
 * the thread's local storage, which sits at the top of its stack, or, when that is
 * not above `from`, at the end of the page. iDrive's code is linked at a fixed place;
 * libraries load below it (NBT) or from 0x78000000 (NBT EVO). */
#ifdef __X86__
#define CODE(w) (((w) >= 0x08048000u && (w) < 0x09855426u) || ((w) >= 0xb8000000u && (w) < 0xba000000u))
#else
#define CODE(w) (((w) >= 0x0020cf08u && (w) < 0x02a9c588u) || ((w) >= 0x78000000u && (w) < 0x7a000000u))
#endif
static void stack_lines(const char *tag, const uint32_t *from)
{
    const uint32_t *top = (const uint32_t *)(void *)__tls();
    char t[260];
    int n = 0, k = 0;
    if (top <= from || (uintptr_t)top - (uintptr_t)from > 0x200000u) {
        top = (const uint32_t *)(((uintptr_t)from | 0xfffu) + 1u);
    }
    for (const uint32_t *p = from; p < top && k < 60; ++p) {
        uint32_t w = *p;
        if (CODE(w)) {
            n += snprintf(t + n, sizeof(t) - (size_t)n, " %08x", w);
            if (++k % 10 == 0) {
                line("%s stack:%s", tag, t);
                n = 0;
            }
        }
    }
    if (n) {
        line("%s stack:%s", tag, t);
    }
}

/* The last graphical context, alone in its file (rewritten in place). */
static void context(const char *text, size_t n)
{
    static int fd = -2;
    const char *at = strstr(text, CONTEXT_TEXT);
    if (!at) {
        return;
    }
    if (fd == -2) {
        int (*ropen)(const char *, int, ...) = NEXT("open");
        fd = ropen(CONTEXT_FILE, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    }
    if (fd >= 0) {
        char t[128];
        int len = snprintf(t, sizeof(t), "%.*s\n", (int)(n - (size_t)(at - text)), at);
        if (len > (int)sizeof(t) - 1) {
            len = (int)sizeof(t) - 1;
        }
        (void)ftruncate(fd, 0);
        (void)pwrite(fd, t, (size_t)len, 0);
    }
}

static void trace_line(const void *scope, char level, const char *text)
{
    static const char *match = (const char *)-1;
    size_t n = text ? strlen(text) : 0;
    while (n > 0 && (text[n - 1] == '\n' || text[n - 1] == '\r')) {
        --n;
    }
    line("%c [%s] %.*s", level, scope_name(scope), (int)(n > 360 ? 360 : n), text ? text : "");
    if (text) {
        context(text, n);
    }
    if (match == (const char *)-1) {
        match = getenv("NBT_SIM_HMI_TRACE_STACK");
    }
    if (match && *match && text && strstr(text, match)) {
        volatile uint32_t here = 0;
        stack_lines("T", (const uint32_t *)&here);
    }
}

int OTF_traceV(const void *scope, const char *fmt, va_list ap)
{
    char t[362];
    vsnprintf(t, sizeof(t), fmt, ap);
    trace_line(scope, 'T', t);
    return 0;
}

int OTF_trace(const void *scope, const char *fmt, ...)
{
    char t[362];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(t, sizeof(t), fmt, ap);
    va_end(ap);
    trace_line(scope, 'T', t);
    return 0;
}

int OTF_error(const void *scope, const char *text)
{
    trace_line(scope, 'E', text);
    return 0;
}

int OTF_warning(const void *scope, const char *text)
{
    trace_line(scope, 'W', text);
    return 0;
}

/* --- what iDrive asked the system for and did not get --- */

int open(const char *path, int oflag, ...)
{
    static int (*real)(const char *, int, ...);
    va_list ap;
    int mode, fd, e;
    if (!real) real = NEXT("open");
    va_start(ap, oflag);
    mode = va_arg(ap, int);
    va_end(ap);
    fd = real(path, oflag, mode);
    e = errno;
    if (fd < 0) sys("open %s: %s (from %p)", path, strerror(e), RA);
    errno = e;
    return fd;
}

int open64(const char *path, int oflag, ...)
{
    static int (*real)(const char *, int, ...);
    va_list ap;
    int mode, fd, e;
    if (!real) real = NEXT("open64");
    va_start(ap, oflag);
    mode = va_arg(ap, int);
    va_end(ap);
    fd = real(path, oflag, mode);
    e = errno;
    if (fd < 0) sys("open %s: %s (from %p)", path, strerror(e), RA);
    errno = e;
    return fd;
}

FILE *fopen(const char *path, const char *m)
{
    static FILE *(*real)(const char *, const char *);
    FILE *f;
    int e;
    if (!real) real = NEXT("fopen");
    f = real(path, m);
    e = errno;
    if (!f) sys("fopen %s: %s (from %p)", path, strerror(e), RA);
    errno = e;
    return f;
}

FILE *fopen64(const char *path, const char *m)
{
    static FILE *(*real)(const char *, const char *);
    FILE *f;
    int e;
    if (!real) real = NEXT("fopen64");
    f = real(path, m);
    e = errno;
    if (!f) sys("fopen %s: %s (from %p)", path, strerror(e), RA);
    errno = e;
    return f;
}

int stat(const char *path, struct stat *st)
{
    static int (*real)(const char *, struct stat *);
    int r, e;
    if (!real) real = NEXT("stat");
    r = real(path, st);
    e = errno;
    if (r != 0) sys("stat %s: %s (from %p)", path, strerror(e), RA);
    errno = e;
    return r;
}

int access(const char *path, int m)
{
    static int (*real)(const char *, int);
    int r, e;
    if (!real) real = NEXT("access");
    r = real(path, m);
    e = errno;
    if (r != 0) sys("access %s: %s (from %p)", path, strerror(e), RA);
    errno = e;
    return r;
}

DIR *opendir(const char *path)
{
    static DIR *(*real)(const char *);
    DIR *d;
    int e;
    if (!real) real = NEXT("opendir");
    d = real(path);
    e = errno;
    if (!d) sys("opendir %s: %s (from %p)", path, strerror(e), RA);
    errno = e;
    return d;
}

int shm_open(const char *path, int oflag, mode_t mode)
{
    static int (*real)(const char *, int, mode_t);
    int fd, e;
    if (!real) real = NEXT("shm_open");
    fd = real(path, oflag, mode);
    e = errno;
    if (fd < 0) sys("shm_open %s: %s (from %p)", path, strerror(e), RA);
    errno = e;
    return fd;
}

void *dlopen(const char *path, int mode)
{
    static void *(*real)(const char *, int);
    void *h;
    if (!real) real = NEXT("dlopen");
    h = real(path, mode);
    sys("dlopen %s: %s (from %p)", path ? path : "(self)", h ? "loaded" : dlerror(), RA);
    return h;
}

/* --- its window and EGL set-up --- */

int screen_create_window_buffers(void *win, int count)
{
    static int (*real)(void *, int);
    int r, e;
    if (!real) real = NEXT("screen_create_window_buffers");
    r = real(win, count);
    e = errno;
    sys("screen_create_window_buffers count=%d -> %d%s%s", count, r, r ? " " : "", r ? strerror(e) : "");
    errno = e;
    return r;
}

int screen_set_window_property_iv(void *win, int pname, const int *p)
{
    static int (*real)(void *, int, const int *);
    int r, e;
    if (!real) real = NEXT("screen_set_window_property_iv");
    r = real(win, pname, p);
    e = errno;
    sys("screen_set_window_property_iv %d: %d %d -> %d", pname, p ? p[0] : 0, p ? p[1] : 0, r);
    errno = e;
    return r;
}

int screen_set_window_property_cv(void *win, int pname, int len, const char *p)
{
    static int (*real)(void *, int, int, const char *);
    int r, e;
    if (!real) real = NEXT("screen_set_window_property_cv");
    r = real(win, pname, len, p);
    e = errno;
    sys("screen_set_window_property_cv %d: '%.*s' -> %d", pname, len > 40 ? 40 : len, p ? p : "", r);
    errno = e;
    return r;
}

unsigned eglChooseConfig(void *dpy, const int *attr, void **cfg, int size, int *num)
{
    static unsigned (*real)(void *, const int *, void **, int, int *);
    char t[220];
    int n = 0;
    unsigned r;
    if (!real) real = NEXT("eglChooseConfig");
    t[0] = '\0';
    for (int i = 0; attr && attr[i] != 0x3038 && i < 40 && n < (int)sizeof(t) - 24; i += 2) {
        n += snprintf(t + n, sizeof(t) - (size_t)n, " %x=%x", attr[i], attr[i + 1]);
    }
    r = real(dpy, attr, cfg, size, num);
    sys("eglChooseConfig%s -> %u, %d config(s)", t, r, num ? *num : -1);
    return r;
}

void *eglCreateWindowSurface(void *dpy, void *cfg, void *win, const int *attr)
{
    static void *(*real)(void *, void *, void *, const int *);
    void *r;
    if (!real) real = NEXT("eglCreateWindowSurface");
    r = real(dpy, cfg, win, attr);
    sys("eglCreateWindowSurface -> %p", r);
    return r;
}

void *eglCreateContext(void *dpy, void *cfg, void *share, const int *attr)
{
    static void *(*real)(void *, void *, void *, const int *);
    void *r;
    if (!real) real = NEXT("eglCreateContext");
    r = real(dpy, cfg, share, attr);
    sys("eglCreateContext config=%p share=%p -> %p", cfg, share, r);
    return r;
}

unsigned eglMakeCurrent(void *dpy, void *draw, void *read, void *ctx)
{
    static unsigned (*real)(void *, void *, void *, void *);
    unsigned r;
    if (!real) real = NEXT("eglMakeCurrent");
    r = real(dpy, draw, read, ctx);
    if (!r) sys("eglMakeCurrent draw=%p context=%p failed", draw, ctx);
    return r;
}

/* --- how it ended --- */

void exit(int code)
{
    static void (*real)(int);
    if (!real) real = NEXT("exit");
    line("exit exit(%d) (from %p)", code, RA);
    real(code);
    for (;;) {
    }
}

void _exit(int code)
{
    static void (*real)(int);
    if (!real) real = NEXT("_exit");
    line("exit _exit(%d) (from %p)", code, RA);
    real(code);
    for (;;) {
    }
}

void abort(void)
{
    static void (*real)(void);
    if (!real) real = NEXT("abort");
    line("exit abort() (from %p)", RA);
    real();
    for (;;) {
    }
}

static void fault(int sig, siginfo_t *si, void *ctx)
{
    ucontext_t *uc = (ucontext_t *)ctx;
    void (*real_exit)(int) = NEXT("_exit");
#ifdef __X86__
    const X86_CPU_REGISTERS *r = &uc->uc_mcontext.cpu;
    line("FAULT signal %d at address %p: pc=%08x sp=%08x bp=%08x", sig, si ? si->si_addr : NULL, r->eip, r->esp, r->ebp);
    line("FAULT eax=%08x ebx=%08x ecx=%08x edx=%08x esi=%08x edi=%08x", r->eax, r->ebx, r->ecx, r->edx, r->esi, r->edi);
    stack_lines("FAULT", (const uint32_t *)(uintptr_t)r->esp);
#else
    const uint32_t *g = (const uint32_t *)uc->uc_mcontext.cpu.gpr;
    const uint32_t *sp = (const uint32_t *)(uintptr_t)g[13];
    line("FAULT signal %d at address %p: pc=%08x lr=%08x sp=%08x", sig, si ? si->si_addr : NULL,
         g[15], g[14], g[13]);
    line("FAULT r0=%08x r1=%08x r2=%08x r3=%08x r4=%08x r5=%08x r6=%08x r7=%08x", g[0], g[1],
         g[2], g[3], g[4], g[5], g[6], g[7]);
    line("FAULT r8=%08x r9=%08x r10=%08x r11=%08x r12=%08x", g[8], g[9], g[10], g[11], g[12]);
    stack_lines("FAULT", sp);
#endif
    real_exit(128 + sig);
}

static void init(void) __attribute__((constructor));
static void init(void)
{
    int (*real)(int, const struct sigaction *, struct sigaction *) = NEXT("sigaction");
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_sigaction = fault;
    sa.sa_flags = SA_SIGINFO;
    real(SIGSEGV, &sa, NULL);
    real(SIGBUS, &sa, NULL);
    real(SIGILL, &sa, NULL);
    real(SIGFPE, &sa, NULL);
}

static void fini(void) __attribute__((destructor));
static void fini(void)
{
    line("exit the process ended through its exit handlers");
}
