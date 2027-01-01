# SPDX-License-Identifier: MPL-2.0
"""NBT Manager on a unit whose disk takes its time: other programs keep it busy, or it has to start
turning again. Its menu stays and takes the knob. Up to 0.60.6 it read its files on its own thread, and
gave its worker 5 s for an answer: closed and started again, or ended by the launcher as silent
(crash-intake #79)."""
from __future__ import annotations

import threading
import time

from . import drive
from .manager import ssh_rc
from .qemu import SimSupervisor

OPERATIONS = 2  # a second, of every drive: a file not in memory takes seconds
SECONDS = 9.0
TIMES = 2
# Read before, so that the menu's own files are not in memory any more.
FORGET = "cat /opt/hmi/ID5/lib/* /opt/hmi/ID5/bin/* /opt/hmi/data/ro/common/* > /dev/null 2>&1; true"
# The knob, a step a second. In one command begun before: a new one needs the disk itself.
TURNS = 14
KNOB = ("i=0; while test $i -lt %d; do %s ctl turn 1 || echo unread; i=$((i+1)); sleep 1; done; echo turned")
ENDED = ("heartbeat or lease lost", "worker channel lost", "manager GUI exited with status", "crash report manager")


def drives(sup: SimSupervisor) -> list[str]:
    with sup.qmp(5.0) as q:
        return [d["device"] for d in q.execute("query-block") if d.get("inserted") and d["device"]]


def limit(sup: SimSupervisor, names: list[str], operations: int) -> None:
    """So many operations a second for these drives; 0: as fast as they are."""
    with sup.qmp(5.0) as q:
        for name in names:
            q.execute("block_set_io_throttle", {"device": name, "bps": 0, "bps_rd": 0, "bps_wr": 0,
                                                "iops": operations, "iops_rd": 0, "iops_wr": 0})


def check(sup: SimSupervisor) -> str:
    """The manager on the screen while the disk is slow, and it is still there; what is wrong ("" nothing)."""
    names = drives(sup)
    if not names:
        raise RuntimeError("QEMU names no drive of this unit")
    for _ in range(TIMES):
        drive.main_menu(sup)
        drive.open_manager(sup)
        time.sleep(2.0)
        ssh_rc(sup, FORGET, timeout=120.0)
        before = drive.log_end(sup)
        turned: list[str] = []
        knob = threading.Thread(target=lambda: turned.append(
            "".join(ssh_rc(sup, KNOB % (TURNS, sup.target.controller), timeout=180.0)[1:])))
        knob.start()
        time.sleep(3.0)
        limit(sup, names, OPERATIONS)
        try:
            time.sleep(SECONDS)
        finally:
            limit(sup, names, 0)
        knob.join()
        if not turned or "turned" not in turned[0]:
            raise RuntimeError(f"the knob was not turned: {''.join(turned).strip()[:120]}")
        said = drive.log_since(sup, before)
        for line in ENDED:
            if line in said:
                return f"the menu was ended or started again on a slow disk ({line})"
        if "unread" in turned[0]:
            return "the menu did not take the knob on a slow disk"
        if not drive.gui_live(sup):
            return "the menu is gone after a slow disk"
    return ""
