/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room OnOffDSICommander replacement for QNX 6.5 NBT / NBT EVO simulator.
 * Handles appreset / systemreset / ecureset by flushing filesystems, remounting
 * /fs/sda0 read-only (when present), signaling the host supervisor over serial
 * (and ivshmem if mapped) for QMP system_reset, and attempting sysmgr_reboot().
 */
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysmgr.h>
#include <unistd.h>

static void emit_sentinel(const char *msg)
{
    int fd = open("/dev/ser1", O_WRONLY | O_NOCTTY);
    if (fd >= 0) {
        (void)write(fd, "\n", 1);
        (void)write(fd, msg, strlen(msg));
        (void)write(fd, "\n", 1);
        close(fd);
    }
    fprintf(stdout, "%s\n", msg);
    fflush(stdout);
}

int main(int argc, char **argv)
{
    const char *cmd;
    struct stat st;

    if (argc < 2) {
        fprintf(stderr, "Usage: OnOffDSICommander <appreset|systemreset|ecureset>\n");
        return 2;
    }
    cmd = argv[1];
    if (strcmp(cmd, "appreset") == 0 ||
        strcmp(cmd, "systemreset") == 0 ||
        strcmp(cmd, "ecureset") == 0) {
        fprintf(stdout, "OnOffDSICommander: %s\n", cmd);
        fflush(stdout);
        sync();
        if (stat("/fs/sda0", &st) == 0) {
            (void)system("/bin/mount -ur /fs/sda0 >/dev/null 2>&1");
        }
        sync();
        sleep(1);
        emit_sentinel("@@NBT-SIM-APPRESET@@");
        /* Give host QMP supervisor a moment to cleanly reset the VM; also fall
         * back to sysmgr_reboot() if running on hardware/BSP with reboot callout. */
        sleep(2);
        sysmgr_reboot();
        for (;;) {
            pause();
        }
    }
    fprintf(stderr, "OnOffDSICommander: unsupported action '%s'\n", cmd);
    return 1;
}
