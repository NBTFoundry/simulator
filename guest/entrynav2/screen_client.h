/* SPDX-License-Identifier: MPL-2.0 */
/* A connection to the display server, one per process; any thread may use it. */
#ifndef SCREEN_CLIENT_H
#define SCREEN_CLIENT_H

#include <errno.h>
#include <pthread.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include "screen_proto.h"

/* Sends m; with answer set, waits for its answer into m. 0, or an errno. */
static int screen_call(ScreenMsg *m, int answer)
{
    static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    static int fd = -1;
    int err = 0;

    pthread_mutex_lock(&lock);
    if (fd < 0) {
        struct sockaddr_un at = {.sun_family = AF_UNIX, .sun_path = SCREEN_SOCKET};
        fd = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
        if (fd >= 0 && connect(fd, (struct sockaddr *)&at, sizeof(at)) != 0) {
            err = errno;
            close(fd);
            fd = -1;
        }
    }
    if (fd < 0) {
        err = err ? err : ENOTCONN;
    } else if (send(fd, m, sizeof(*m), MSG_NOSIGNAL) != (ssize_t)sizeof(*m)) {
        err = errno;
    } else if (answer) {
        ssize_t got;
        do {
            got = recv(fd, m, sizeof(*m), 0);
        } while (got < 0 && errno == EINTR);
        err = got == (ssize_t)sizeof(*m) ? m->error : EPIPE;
    }
    pthread_mutex_unlock(&lock);
    return err;
}

#endif
