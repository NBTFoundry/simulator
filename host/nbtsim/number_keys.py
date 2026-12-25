# SPDX-License-Identifier: MPL-2.0
"""NBT EVO's number keys 1 to 8 over an application: iDrive gets them only with one that leaves them
to it (capability number-keys), else a press ran the driver's favourite behind the application.

The simulated iDrive keeps no favourites, so a press shows as the line of its trace alone."""
from __future__ import annotations

import re
import time

from . import drive
from .manager import ssh_rc
from .phone import ctl
from .qemu import SimSupervisor

TRACE = "/tmp/hmi-trace.log"
PRESSED = re.compile(r"onFuncBMB\b.*changed.*\bpressed")
SHIM = "fblock=0x15 fkt=0x0c02"  # the shim's own line on a number key, passed on or held
RELEASED, TOUCHED, DOWN = 0, 1, 2  # a key's states on MOST (function 0xC02, a byte for each key)
KEY = 3


def key_bytes(key: int, state: int) -> str:
    """What the controller says with one key in this state and the others released."""
    return "set 15 0c c02 " + " ".join(f"{state if n == key else RELEASED:02x}" for n in range(1, 9))


def trace(sup: SimSupervisor) -> str:
    """iDrive's trace, all of it: the unit has no tail."""
    text = ssh_rc(sup, f"cat {TRACE}", timeout=60.0)[1]
    if not text:
        raise RuntimeError(f"iDrive's trace {TRACE} cannot be read")
    return text


def reaches_idrive(sup: SimSupervisor) -> bool:
    """One key pressed as a finger does it; whether iDrive took the press. An error when the shim, which
    says in the manager's log what it does with a key, did not see it: nothing was tried then."""
    said, before = drive.log_end(sup), len(trace(sup))
    for state, seconds in ((TOUCHED, 0.2), (DOWN, 0.3), (TOUCHED, 0.1), (RELEASED, 2.5)):
        ctl(sup, key_bytes(KEY, state))
        time.sleep(seconds)
    if SHIM not in drive.log_since(sup, said):
        raise RuntimeError("the key did not get to iDrive's shim")
    return PRESSED.search(trace(sup)[before:]) is not None


def check(sup: SimSupervisor, app: str, left: bool) -> str:
    """The application opened, a number key pressed, the application left; what is wrong ("" nothing).
    left: it leaves the number keys to iDrive."""
    drive.open_app(sup, app)
    time.sleep(4.0)
    if reaches_idrive(sup) != left:
        return f"iDrive does not get a number key that {app} leaves to it" if left else \
            f"iDrive gets a number key behind {app}"
    if not drive.gui_live(sup):
        return f"a number key took {app} off the screen"
    drive.leave_app(sup, lambda: not drive.running(sup, app))
    return ""
