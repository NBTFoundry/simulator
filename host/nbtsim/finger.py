# SPDX-License-Identifier: MPL-2.0
"""NBT EVO's touch screen over an application that does not take it: the finger must do nothing.
iDrive behind the application would follow it unseen, and take the screen (NBT Manager up to 0.55.0)."""
from __future__ import annotations

import struct
import time

from . import drive
from .phone import finger
from .qemu import SimSupervisor

# iDrive's upper left corner is the way to its main menu.
PLACES = {"a tap in the middle": [720, 270], "a tap in the upper left corner": [45, 30],
          "a drag to the left": [1100, 270, 300, 270]}


def asks_for(package: str, capability: str) -> bool:
    """Whether an application's package (.nbt) names a capability of the manager's bridge."""
    with open(package, "rb") as fh:
        head = fh.read(16)
        size = struct.unpack(">I", head[8:12])[0] if head.startswith(b"NBTMGR") and len(head) == 16 else 0
        fields = fh.read(size).decode("utf-8", "replace").splitlines()
    return any(capability in value.split(",") for key, _, value in (line.partition("=") for line in fields)
               if key in ("bridge", "bridge-optional"))


def takes_touch(package: str) -> bool:
    """Whether an application's package (.nbt) asks for the touch screen."""
    return asks_for(package, "touch")


def check(sup: SimSupervisor, app: str) -> str:
    """The application opened, touched and left; what is wrong ("" nothing)."""
    drive.open_app(sup, app)
    time.sleep(4.0)
    for name, at in PLACES.items():
        before = drive.context(sup)
        finger(sup, at)
        time.sleep(3.0)
        after = drive.context(sup)
        if after != before or not drive.gui_live(sup):
            return f"{name} of {app} took iDrive from {before} to {after}" + \
                ("" if drive.gui_live(sup) else ", and the application off the screen")
    drive.leave_app(sup, lambda: not drive.running(sup, app))
    return ""
