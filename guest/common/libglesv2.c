/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room GLES 2.0 client library (`libGLESv2.so.1`) forwarding the 142
 * GLES 2.0 commands through NBTFoundry SDK's wire stream to /dev/sim-screen;
 * binary shaders are turned into GLSL on the way (gles_shader_binary.c), and
 * what each program draws can be logged (gles_stats.c).
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

#include "gl_encode.c"
#include "gles2_exports.c"
#include "gles_shader_binary.c"
#include "gles_stats.c"
#include "sim_gpu_proto.h"

typedef int (*sim_gl_run_fn)(void *win_ctx, const char *shm_name, uint32_t cmd_bytes,
                             uint32_t is_swap, uint32_t swap_interval,
                             uint32_t *out_res_bytes, int32_t *out_status);

static uint8_t *g_arena = NULL;
static char g_shm_name[SIM_GPU_SHM_MAX];
static void *g_win_ctx = NULL;
static sim_gl_run_fn g_run_fn = NULL;

static int ensure_arena(void)
{
    if (g_arena) {
        return 0;
    }
    snprintf(g_shm_name, sizeof(g_shm_name), "/sim-gl-%d", (int)getpid());
    shm_unlink(g_shm_name);
    int fd = shm_open(g_shm_name, O_RDWR | O_CREAT | O_TRUNC, 0600);
    if (fd < 0) {
        return -1;
    }
    if (ftruncate(fd, (off_t)NBT_ARENA_SIZE) != 0) {
        close(fd);
        shm_unlink(g_shm_name);
        g_shm_name[0] = '\0';
        return -1;
    }
    void *p = mmap(NULL, NBT_ARENA_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) {
        shm_unlink(g_shm_name);
        g_shm_name[0] = '\0';
        return -1;
    }
    g_arena = (uint8_t *)p;
    return 0;
}

static int run_cb(uint32_t bytes)
{
    if (!g_run_fn || !g_win_ctx || !g_arena) {
        return -1;
    }
    uint32_t res_bytes = 0;
    int32_t st = 0;
    uint64_t t0 = st_run_begin();
    int rc = g_run_fn(g_win_ctx, g_shm_name, bytes, 0u, 0u, &res_bytes, &st);
    st_run_end(t0, bytes);
    return rc;
}

int sim_gles_bind_context(void *win_ctx, sim_gl_run_fn run_fn)
{
    if (!win_ctx || !run_fn) {
        g_win_ctx = NULL;
        g_run_fn = NULL;
        nbtgl_attach(NULL, NULL);
        return 0;
    }
    if (ensure_arena() != 0) {
        return -1;
    }
    g_win_ctx = win_ctx;
    g_run_fn = run_fn;
    nbtgl_attach(g_arena, run_cb);
    return 0;
}

int sim_gles_flush_swap(int swap_interval)
{
    if (!g_run_fn || !g_win_ctx || !g_arena) {
        return -1;
    }
    st_frame();
    uint32_t pending = nbtgl_take();
    uint32_t res_bytes = 0;
    int32_t st = 0;
    uint64_t t0 = st_run_begin();
    int rc = g_run_fn(g_win_ctx, g_shm_name, pending, 1u, (uint32_t)(swap_interval ? 1 : 0),
                      &res_bytes, &st);
    st_run_end(t0, pending);
    return rc;
}

/* glGetError costs a round trip to the host, and iDrive asks after nearly
 * every call (about 800 times a frame). NBT_SIM_GL_ERRORS=0 answers "no error"
 * here instead; NBT EVO's sim-hmi sets it for iDrive. The first errors a program is told of are in
 * /tmp/sim-gl-errors.log, each with the code that asked. */
GL_APICALL GLenum GL_APIENTRY glGetError(void)
{
    static int ask = -1, told;
    GLenum error;
    if (ask < 0) {
        const char *v = getenv("NBT_SIM_GL_ERRORS");
        ask = !(v && v[0] == '0');
    }
    error = ask ? sim_raw_glGetError() : 0 /* GL_NO_ERROR */;
    if (error && told < 200) {
        FILE *log = fopen("/tmp/sim-gl-errors.log", told++ ? "a" : "w");
        if (log) {
            fprintf(log, "%d: 0x%04X at %p\n", (int)getpid(), (unsigned)error, __builtin_return_address(0));
            fclose(log);
        }
    }
    return error;
}

void *sim_gles_get_proc(const char *name)
{
    return name ? nbtgl_proc(name) : NULL;
}

__attribute__((destructor)) static void sim_gles_cleanup(void)
{
    if (g_arena) {
        munmap(g_arena, NBT_ARENA_SIZE);
        g_arena = NULL;
    }
    if (g_shm_name[0]) {
        shm_unlink(g_shm_name);
        g_shm_name[0] = '\0';
    }
}
