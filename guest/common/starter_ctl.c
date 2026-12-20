/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room CLI to send package control devctls to /dev/starter/start
 * (same 0x800c050f / 0xc0080508 interface used by NBT Manager).
 */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define DCMD_STARTER_PKG_CTRL   0x800c050fu
#define DCMD_STARTER_PKG_QUERY  0xc0080508u
#define STARTER_CMD_RUN         2u
#define STARTER_CMD_STOP        3u

int main(int argc, char **argv)
{
    int fd;
    uint32_t domain, pkg;

    if (argc < 4) {
        fprintf(stderr, "Usage: starter-ctl <run|stop|status> <domain> <package>\n");
        return 2;
    }
    domain = (uint32_t)strtoul(argv[2], NULL, 0);
    pkg = (uint32_t)strtoul(argv[3], NULL, 0);

    fd = open("/dev/starter/start", O_RDWR);
    if (fd < 0) {
        perror("starter-ctl: open(/dev/starter/start)");
        return 1;
    }

    if (strcmp(argv[1], "run") == 0 || strcmp(argv[1], "stop") == 0) {
        uint32_t msg[3];
        int err;
        msg[0] = domain;
        msg[1] = pkg;
        msg[2] = (strcmp(argv[1], "run") == 0) ? STARTER_CMD_RUN : STARTER_CMD_STOP;
        err = devctl(fd, DCMD_STARTER_PKG_CTRL, msg, sizeof(msg), NULL);
        close(fd);
        if (err != EOK) {
            fprintf(stderr, "starter-ctl: devctl failed: %s (%d)\n", strerror(err), err);
            return 1;
        }
        printf("starter-ctl: OK %s %u.%u\n", argv[1], domain, pkg);
        return 0;
    }

    if (strcmp(argv[1], "status") == 0) {
        uint32_t msg[2];
        int err;
        msg[0] = domain;
        msg[1] = pkg;
        err = devctl(fd, DCMD_STARTER_PKG_QUERY, msg, sizeof(msg), NULL);
        close(fd);
        if (err != EOK) {
            fprintf(stderr, "starter-ctl: status devctl failed: %s (%d)\n", strerror(err), err);
            return 1;
        }
        printf("starter-ctl: status %u.%u = %u\n", domain, pkg, msg[1]);
        return 0;
    }

    close(fd);
    fprintf(stderr, "starter-ctl: unknown command '%s'\n", argv[1]);
    return 2;
}
