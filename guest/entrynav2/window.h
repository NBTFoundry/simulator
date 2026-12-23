/* SPDX-License-Identifier: MPL-2.0 */
/*
 * The window shared with the PC (common/sim_gpu_proto.h): memory kept from the kernel,
 * simshm=<size>M@<address> on its command line. NULL: a message is on stderr.
 */
#ifndef NBT_SIM_WINDOW_H
#define NBT_SIM_WINDOW_H

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "sim_gpu_proto.h"

static uint8_t *window_map(const char *who)
{
    char line[1024];
    FILE *f = fopen("/proc/cmdline", "r");
    const char *at = NULL;
    unsigned long mb = 0, base = 0;

    if (f && fgets(line, sizeof(line), f)) {
        at = strstr(line, "simshm=");
    }
    if (f) {
        fclose(f);
    }
    if (!at || sscanf(at, "simshm=%luM@%lx", &mb, &base) != 2 || (mb << 20) < SIM_GPU_BAR2_SIZE) {
        fprintf(stderr, "%s: no simshm= on the kernel's command line\n", who);
        return NULL;
    }
    int fd = open("/dev/mem", O_RDWR);
    void *p = fd < 0 ? MAP_FAILED : mmap(NULL, SIM_GPU_BAR2_SIZE, PROT_READ | PROT_WRITE, MAP_SHARED, fd, (off_t)base);
    if (p == MAP_FAILED) {
        fprintf(stderr, "%s: the window at %#lx: %s\n", who, base, strerror(errno));
    }
    if (fd >= 0) {
        close(fd);
    }
    return p == MAP_FAILED ? NULL : p;
}

#endif
