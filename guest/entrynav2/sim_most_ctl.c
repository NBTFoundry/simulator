/* SPDX-License-Identifier: MPL-2.0 */
/* sim-most ctl <command>: the car on the simulated bus (sim_car.c), by the name and with the
 * words it has on the other units. */
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

int main(int argc, char **argv) {
    struct sockaddr_un at = { .sun_family = AF_UNIX, .sun_path = "/run/nbt-sim/car" };
    char line[512] = "", out[8192];
    int fd = socket(AF_UNIX, SOCK_SEQPACKET, 0), i;
    size_t used = 0;
    ssize_t n;
    if (argc < 3 || strcmp(argv[1], "ctl")) { fputs("sim-most ctl <command>\n", stderr); return 2; }
    for (i = 2; i < argc && used + 1 < sizeof line; i++)
        used += (size_t)snprintf(line + used, sizeof line - used, "%s%s", i > 2 ? " " : "", argv[i]);
    if (fd < 0 || connect(fd, (struct sockaddr *)&at, sizeof at)) { fputs("sim-most: not running\n", stderr); return 1; }
    if (send(fd, line, strlen(line), 0) < 0 || (n = recv(fd, out, sizeof out - 1, 0)) <= 0) { perror("sim-most"); return 1; }
    out[n] = 0;
    fputs(out, stdout);
    return !strncmp(out, "sim-most:", 9);
}
