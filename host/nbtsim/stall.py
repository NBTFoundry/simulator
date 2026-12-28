# SPDX-License-Identifier: MPL-2.0
"""NBT Manager on a unit that stands still for some seconds: something more urgent keeps the processor, so
none of its processes runs. The one that watches the menu must not take that for a menu that hangs, and
end it (NBT Manager up to 0.55.0); nor may the menu take it for a worker that is silent, and leave
(up to 0.57.1)."""
from __future__ import annotations

import time

from . import drive
from .manager import ssh_rc
from .qemu import SimSupervisor

SECONDS = 5  # of the unit's clock, in whole ones: at least 4; the manager gives its menu 3
HOLD = "/tmp/hold.sh"
HOLD_SCRIPT = f"e=$((SECONDS + {SECONDS}))\nwhile test $SECONDS -lt $e\ndo :\ndone\necho held\n"
PROCESSORS = 2  # as many copies, or the others go on beside it
GAVE_UP = ("worker channel lost", "manager GUI exited with status", "crash report manager")
TIMES = 3  # with two processors the menu may be first to run again: 1 in 7


def check(sup: SimSupervisor) -> str:
    """The manager on the screen, the unit held, and it is still there; what is wrong ("" nothing)."""
    drive.open_manager(sup)
    time.sleep(4.0)
    ssh_rc(sup, f"cat > {HOLD}", stdin_data=HOLD_SCRIPT.encode())
    for _ in range(TIMES):
        before = drive.log_end(sup)
        said = ssh_rc(sup, f"on -p 60 sh {HOLD} & " * (PROCESSORS - 1) + f"on -p 60 sh {HOLD}; wait", timeout=180.0)[1]
        if said.count("held") != PROCESSORS:
            raise RuntimeError(f"the unit was not held: {said.strip()[:120]}")
        time.sleep(3.0)
        said = drive.log_since(sup, before)
        if "heartbeat or lease lost" in said:
            return f"the menu was ended and started again after the unit had stood still for {SECONDS} s"
        # The menu that gives up on its worker is started again too, hidden: its process is there, its
        # picture is not (NBT Manager up to 0.57.1, where the 64 applications' check then found no menu).
        for line in GAVE_UP:
            if line in said:
                return (f"the menu gave up after the unit had stood still for {SECONDS} s and was started "
                        f"again ({line})")
        if not drive.gui_live(sup):
            return f"the menu is gone after the unit had stood still for {SECONDS} s"
    return ""
