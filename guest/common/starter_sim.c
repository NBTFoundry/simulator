/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room fallback /dev/starter resource manager for QNX 6.5 simulator.
 * Exposes /dev/starter/start (devctl 0x800c050f RUN/STOP, 0xc0080508 query) and
 * /dev/starter/status/overview. Used only if unmodified BMW starter cannot run
 * cleanly without OMAP5 hardware (and reusable on future x86 NBT).
 */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <spawn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/dispatch.h>
#include <sys/iofunc.h>
#include <sys/resmgr.h>
#include <unistd.h>

#define DCMD_STARTER_PKG_CTRL   0x800c050fu
#define DCMD_STARTER_PKG_QUERY  0xc0080508u
#define STARTER_CMD_RUN         2u
#define STARTER_CMD_STOP        3u

extern char **environ;

static uint32_t g_pkg_state[128];

static int spawn_bg(const char *path, char *const argv[])
{
    pid_t pid = -1;
    int err = posix_spawn(&pid, path, NULL, NULL, argv, environ);
    if (err != 0) {
        fprintf(stderr, "starter-sim: spawn %s failed: %s\n", path, strerror(err));
        return -1;
    }
    fprintf(stderr, "starter-sim: started %s (pid %d)\n", path, (int)pid);
    return 0;
}

static void start_opt_debug(void)
{
    char *pty_argv[] = { "/bin/devc-pty", NULL };
    /* SSH above the applications and iDrive, unlike a car's: one that keeps the CPU would lock
     * out whoever is to look at it. */
    char *inetd_argv[] = { "/bin/on", "-p", "30", "/bin/inetd", "/etc/inetd.conf", NULL };
    char *qconn_argv[] = { "/bin/qconn", NULL };
    if (access("/dev/ptyp0", F_OK) != 0) {
        (void)spawn_bg("/bin/devc-pty", pty_argv);
        sleep(1);
    }
    (void)spawn_bg("/bin/on", inetd_argv);
    if (access("/bin/qconn", X_OK) == 0) {
        (void)spawn_bg("/bin/qconn", qconn_argv);
    }
}

static int starter_devctl(resmgr_context_t *ctp, io_devctl_t *msg, RESMGR_OCB_T *raw_ocb)
{
    iofunc_ocb_t *ocb = (iofunc_ocb_t *)raw_ocb;
    int sts;
    void *data;
    uint32_t dcmd;

    sts = iofunc_devctl_default(ctp, msg, ocb);
    if (sts != (int)_RESMGR_DEFAULT) {
        return sts;
    }
    dcmd = (uint32_t)msg->i.dcmd;
    data = _DEVCTL_DATA(msg->i);

    if (dcmd == DCMD_STARTER_PKG_CTRL) {
        uint32_t *req = (uint32_t *)data;
        uint32_t domain = req[0];
        uint32_t pkg = req[1];
        uint32_t cmd = req[2];
        if (cmd > STARTER_CMD_STOP || pkg >= 128u) {
            return EINVAL;
        }
        fprintf(stderr, "starter-sim: ctrl %u.%u cmd=%u\n", domain, pkg, cmd);
        if (domain == 0 && pkg == 0 && cmd == STARTER_CMD_RUN) {
            if (g_pkg_state[0] != STARTER_CMD_RUN) {
                start_opt_debug();
            }
            g_pkg_state[0] = STARTER_CMD_RUN;
        } else {
            g_pkg_state[pkg] = cmd;
        }
        memset(&msg->o, 0, sizeof(msg->o));
        msg->o.ret_val = EOK;
        return _RESMGR_PTR(ctp, &msg->o, sizeof(msg->o));
    }

    if (dcmd == DCMD_STARTER_PKG_QUERY) {
        uint32_t *req = (uint32_t *)data;
        uint32_t pkg = req[1];
        if (pkg >= 128u) {
            return EINVAL;
        }
        req[1] = g_pkg_state[pkg] ? g_pkg_state[pkg] : STARTER_CMD_STOP;
        memset(&msg->o, 0, sizeof(msg->o));
        msg->o.ret_val = EOK;
        msg->o.nbytes = 8;
        return _RESMGR_PTR(ctp, &msg->o, sizeof(msg->o) + 8);
    }

    return ENOSYS;
}

static int overview_read(resmgr_context_t *ctp, io_read_t *msg, RESMGR_OCB_T *raw_ocb)
{
    iofunc_ocb_t *ocb = (iofunc_ocb_t *)raw_ocb;
    char buf[512];
    int len;
    int nleft;

    if (iofunc_read_verify(ctp, msg, ocb, NULL) != EOK) {
        return errno;
    }
    len = snprintf(buf, sizeof(buf),
                   "0-000 | OPT_DEBUG                 | %s\n"
                   "0-014 | HMI                       | %s\n",
                   (g_pkg_state[0] == STARTER_CMD_RUN) ? "RUN" : "STOP",
                   (g_pkg_state[14] == STARTER_CMD_RUN) ? "RUN" : "STOP");
    if (ocb->offset >= len) {
        _IO_SET_READ_NBYTES(ctp, 0);
        return _RESMGR_NPARTS(0);
    }
    nleft = len - (int)ocb->offset;
    if (nleft > (int)msg->i.nbytes) {
        nleft = (int)msg->i.nbytes;
    }
    MsgReply(ctp->rcvid, nleft, buf + ocb->offset, (size_t)nleft);
    ocb->offset += nleft;
    return _RESMGR_NOREPLY;
}

int main(void)
{
    dispatch_t *dpp;
    dispatch_context_t *ctp;
    resmgr_attr_t rattr;
    resmgr_connect_funcs_t cfuncs_start, cfuncs_ov;
    resmgr_io_funcs_t ifuncs_start, ifuncs_ov;
    iofunc_attr_t attr_start, attr_ov;

    g_pkg_state[0] = STARTER_CMD_STOP;
    g_pkg_state[14] = STARTER_CMD_STOP;

    dpp = dispatch_create();
    if (!dpp) {
        perror("starter-sim: dispatch_create");
        return 1;
    }

    memset(&rattr, 0, sizeof(rattr));
    rattr.nparts_max = 1;
    rattr.msg_max_size = 2048;

    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cfuncs_start, _RESMGR_IO_NFUNCS, &ifuncs_start);
    ifuncs_start.devctl = starter_devctl;
    iofunc_attr_init(&attr_start, S_IFNAM | 0666, 0, 0);

    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cfuncs_ov, _RESMGR_IO_NFUNCS, &ifuncs_ov);
    ifuncs_ov.read = overview_read;
    iofunc_attr_init(&attr_ov, S_IFNAM | 0444, 0, 0);

    if (resmgr_attach(dpp, &rattr, "/dev/starter/start", _FTYPE_ANY, 0,
                      &cfuncs_start, &ifuncs_start, &attr_start) == -1 ||
        resmgr_attach(dpp, &rattr, "/dev/starter/status/overview", _FTYPE_ANY, 0,
                      &cfuncs_ov, &ifuncs_ov, &attr_ov) == -1) {
        perror("starter-sim: resmgr_attach");
        return 1;
    }

    fprintf(stderr, "starter-sim: ready (/dev/starter/start)\n");
    ctp = dispatch_context_alloc(dpp);
    for (;;) {
        ctp = dispatch_block(ctp);
        if (!ctp) {
            return 1;
        }
        dispatch_handler(ctp);
    }
    return 0;
}
