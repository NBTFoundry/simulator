/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room stand-in for the original NBT's /opt/sys/bin/WalControl, on the
 * simulator's compositor (sim-screen in WAL mode). What NBT Manager runs:
 *
 *   WalControl info                 the window table, to the system log only
 *   WalControl zorder <id> <z>      a lower z is in front
 *   WalControl <id> visible 0|1
 *
 * `info` writes what the manager reads back from /dev/slog: a start line
 * carrying this process's pid, then three lines per window (ids in decimal).
 * The line formats are the manager's own reading of the firmware
 * (manager/src/display/wal_table.cpp), not a capture from a unit.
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

static int info(void)
{
    SimDevWalList table;
    if (list(&table)) {
        return 1;
    }
    say("[wal::libwal] version = nbt-sim, pid = %d", (int)getpid());
    for (uint32_t i = 0; i < table.count && i < SIM_GPU_WAL_MAX; ++i) {
        say("[wal] Window id: %u", table.win[i].id);
        say("[wal] Z-Order: %d", (int)table.win[i].z);
        say("[wal] Is visible: %s", table.win[i].visible ? "yes" : "no");
    }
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
