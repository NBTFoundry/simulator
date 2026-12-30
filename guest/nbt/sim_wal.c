/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room stand-in for NBT's /opt/sys/bin/WalControl, on the
 * simulator's compositor (sim-screen in WAL mode). What NBT Manager runs:
 *
 *   WalControl info                 the window table, printed
 *   WalControl zorder <id> <z>      a lower z is in front
 *   WalControl <id> visible 0|1
 *
 * `info` does what libwal 1004f does: a start line carrying this process's pid
 * in the system log, and the table on stdout (printf), a block per window (ids
 * in decimal) between a "version" and a "TOTAL" line. The formats are the
 * library's own; the values a window has no use for here are made up.
 * The system log has the windows too unless NBT Manager 0.60.4 or later is
 * installed and was opened: the ones before read them there only.
 *
 * For tests, not on a unit:
 *   sim-wal sim list                         the table on stdout
 *   sim-wal sim window <id> <z> <visible>    a firmware window (no pixels), made or changed
 *   sim-wal sim destroy <id>
 *   sim-wal sim wake                         the server's "wake up" notice
 */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/slog.h>
#include <sys/slogcodes.h>
#include <unistd.h>

#include "sim_gpu_proto.h"

static int g_fd = -1;

static void say(const char *fmt, ...)
{
    char text[200];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(text, sizeof(text), fmt, ap);
    va_end(ap);
    (void)slogf(_SLOG_SETCODE(_SLOGC_TEST, 0), _SLOG_INFO, "%s", text);
}

static int number(const char *text, long *out)
{
    char *end = NULL;
    errno = 0;
    *out = strtol(text, &end, 0);
    return end != text && *end == 0 && !errno;
}

static int set(uint32_t id, uint32_t what, long value, long value2)
{
    SimDevWalSet req;
    memset(&req, 0, sizeof(req));
    req.id = id;
    req.what = what;
    req.value = (int32_t)value;
    req.value2 = (int32_t)value2;
    int err = devctl(g_fd, DCMD_SIM_WAL_SET, &req, sizeof(req), NULL);
    if (err != EOK) {
        fprintf(stderr, "WalControl: window %u: %s\n", id, strerror(err));
        return 1;
    }
    return 0;
}

static int list(SimDevWalList *out)
{
    memset(out, 0, sizeof(*out));
    int err = devctl(g_fd, DCMD_SIM_WAL_LIST, out, sizeof(*out), NULL);
    if (err != EOK) {
        fprintf(stderr, "WalControl: no window table: %s\n", strerror(err));
        return 1;
    }
    return 0;
}

/* The manager's own record; an update not finished yet: the one before may still run. */
static int older_manager(void)
{
    long sequence = 0;
    int stable = 0;
    char line[256];
    FILE *in = fopen("/var/opt/nbt-manager/state/manager/activation", "r");
    while (in && fgets(line, sizeof(line), in)) {
        (void)sscanf(line, "sequence=%ld", &sequence);
        stable |= !strncmp(line, "phase=stable", 12);
    }
    if (in) {
        fclose(in);
    }
    return !stable || sequence < 60004;
}

static int info(void)
{
    SimDevWalList table;
    if (list(&table)) {
        return 1;
    }
    static const char rule[] = "------------------------------------------------------";
    const int logged = older_manager();
    say("[wal::libwal] version = nbt-sim, pid = %d", (int)getpid());
    printf("[wal] version = 1004f, build date = nbt-sim\n"
           "[wal] current used WAL only heap: 0 bytes\n"
           "[wal] ======================================================\n");
    for (uint32_t i = 0; i < table.count && i < SIM_GPU_WAL_MAX; ++i) {
        const unsigned id = table.win[i].id;
        const int z = (int)table.win[i].z;
        const char *visible = table.win[i].visible ? "true" : "false";
        if (logged) {
            say("[wal] Window id: %u", id);
            say("[wal] Z-Order: %d", z);
            say("[wal] Is visible: %s", table.win[i].visible ? "yes" : "no");
        }
        printf("[wal] Window id: %u\n[wal] Window name: SIM\n[wal] %s\n"
               "[wal] Destination Viewport:  [0/0] [0/0]\n"
               "[wal] Source      Viewport:  [0/0] [0/0]\n"
               "[wal] Buffer      Size:      [0/0]\n"
               "[wal] Z-Order:    %d\n[wal] Alpha:      255\n[wal] Is visible: %s\n"
               "[wal] Type:       0\n[wal] Watchdogs active  : false\n"
               "[wal] Was never rendered: false\n[wal] fps:        0.000000\n[wal] %s\n",
               id, rule, z, visible, rule);
    }
    printf("[wal] TOTAL           size = %10llu = %7lluk = %4lluM\n", 0ULL, 0ULL, 0ULL);
    return 0;
}

static int sim(int argc, char **argv)
{
    long id = 0, z = 0, visible = 0;
    if (argc == 1 && !strcmp(argv[0], "list")) {
        SimDevWalList table;
        if (list(&table)) {
            return 1;
        }
        for (uint32_t i = 0; i < table.count && i < SIM_GPU_WAL_MAX; ++i) {
            printf("WAL 0x%x z=%d visible=%u bound=%u\n", table.win[i].id, (int)table.win[i].z,
                   table.win[i].visible, table.win[i].bound);
        }
        return 0;
    }
    if (argc == 4 && !strcmp(argv[0], "window") && number(argv[1], &id) && number(argv[2], &z) &&
        number(argv[3], &visible)) {
        return set((uint32_t)id, SIM_WAL_CREATE, z, visible) ||
               set((uint32_t)id, SIM_WAL_SET_Z, z, 0) ||
               set((uint32_t)id, SIM_WAL_SET_VISIBLE, visible, 0);
    }
    if (argc == 2 && !strcmp(argv[0], "destroy") && number(argv[1], &id)) {
        return set((uint32_t)id, SIM_WAL_DESTROY, 0, 0);
    }
    if (argc == 1 && !strcmp(argv[0], "wake")) {
        return set(0, SIM_WAL_WAKE, 0, 0);
    }
    fprintf(stderr, "usage: sim-wal sim list | window <id> <z> <visible> | destroy <id> | wake\n");
    return 64;
}

int main(int argc, char **argv)
{
    long id = 0, value = 0;
    g_fd = open(SIM_GPU_DEV_PATH, O_RDWR);
    if (g_fd < 0) {
        fprintf(stderr, "WalControl: %s: %s\n", SIM_GPU_DEV_PATH, strerror(errno));
        return 1;
    }
    if (argc == 2 && !strcmp(argv[1], "info")) {
        return info();
    }
    if (argc == 4 && !strcmp(argv[1], "zorder") && number(argv[2], &id) && number(argv[3], &value)) {
        return set((uint32_t)id, SIM_WAL_SET_Z, value, 0);
    }
    if (argc == 4 && !strcmp(argv[2], "visible") && number(argv[1], &id) && number(argv[3], &value)) {
        return set((uint32_t)id, SIM_WAL_SET_VISIBLE, value, 0);
    }
    if (argc >= 2 && !strcmp(argv[1], "sim")) {
        return sim(argc - 2, argv + 2);
    }
    fprintf(stderr, "usage: WalControl info | zorder <id> <z> | <id> visible 0|1\n");
    return 64;
}
