# SPDX-License-Identifier: MPL-2.0
"""An application left for iDrive with MENU, as a driver leaves one: it waits aside, unseen and
paused, until its App shortcut brings it back or the manager ends it after two minutes.

Not on NBT EVO, where MENU over an application is the application's."""
from __future__ import annotations

import random
import threading
import time

from . import drive
from .manager import ssh_rc
from .phone import ctl, wait_for
from .qemu import SimSupervisor

PRESSES = 3  # NBT's iDrive misses a MENU now and then (NBT Manager up to 0.54.2): pressed again, as a driver would


class Wrong(RuntimeError):
    """What did not go as it should."""


def _log(sup: SimSupervisor) -> str:
    return ssh_rc(sup, f"cat {drive.DEBUG_LOG} 2>/dev/null", timeout=60.0)[1]


def _shown(sup: SimSupervisor, app: str) -> int:
    return _log(sup).count(f"handing the panel to {app}")


def use_idrive(sup: SimSupervisor, seconds: float, dice: random.Random) -> None:
    """iDrive's main menu, the menu that lists the manager, and out of it; nothing in it is chosen."""
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        for step in ("turn -6", "push", dice.choice(["turn 1", "turn 3", "turn -2"]), dice.choice(["key back", "key menu"])):
            ctl(sup, step)
            time.sleep(dice.uniform(0.5, 2.5))
    ctl(sup, "key menu")
    time.sleep(1.5)


def leave_and_return(sup: SimSupervisor, app: str, seconds: float, dice: random.Random) -> list[str]:
    """The application on the screen is left with MENU, iDrive used, the application brought back by its
    App shortcut and ended with BACK. Remarks; Wrong when it went otherwise."""
    remarks = []
    for press in range(PRESSES):
        ctl(sup, "key menu")
        if wait_for(lambda: not drive.gui_live(sup), 10.0):
            break
        remarks.append(f"MENU over {app}: iDrive did not take press {press + 1}")
    else:
        raise Wrong(f"MENU does not lead from {app} to iDrive")
    by_itself = f"{app} comes back"
    before = _log(sup).count(by_itself)
    use_idrive(sup, seconds, dice)
    if _log(sup).count(by_itself) > before:
        raise Wrong(f"{app} came back on the screen by itself while iDrive was used")
    shown = _shown(sup, app)
    drive.open_app(sup, app)  # raises Behind
    if not wait_for(lambda: _shown(sup, app) > shown, 10.0):
        raise Wrong(f"{app} did not come back on the screen")
    time.sleep(dice.uniform(1.0, 4.0))
    drive.leave_app(sup, lambda: not drive.running(sup, app))
    time.sleep(6.0)
    if drive.running(sup, app):
        raise Wrong(f"{app} is still there, or came back by itself, after BACK had ended it")
    return remarks


def menu_as_it_starts(sup: SimSupervisor, app: str, after: float) -> None:
    """MENU pressed `after` seconds after the manager came up to start the application: it is on the
    screen then, or paused, or was not started. It never runs on unseen."""
    before = _log(sup).count(f"{app}: paused")

    def press() -> None:
        if wait_for(lambda: drive.gui_live(sup), 90.0, 0.05):
            time.sleep(after)
            ctl(sup, "key menu")

    presser = threading.Thread(target=press)
    presser.start()
    try:
        drive.open_app(sup, app)
    except RuntimeError:
        pass  # MENU came first: not started
    presser.join()
    time.sleep(4.0)
    if drive.running(sup, app) and not drive.gui_live(sup) and _log(sup).count(f"{app}: paused") == before:
        raise Wrong(f"{app} runs on unseen: MENU was pressed {after:.1f} s after the manager came up to start it")


def check(sup: SimSupervisor, app: str) -> str:
    """Both, for a manager's release; what is wrong ("" nothing). Ends with nothing running."""
    dice = random.Random(1)
    try:
        for after in (0.2, 0.6):
            menu_as_it_starts(sup, app, after)
            if drive.running(sup, app):
                drive.open_app(sup, app)
                time.sleep(2.0)
                drive.leave_app(sup, lambda: not drive.running(sup, app))
            for _ in range(PRESSES):
                if not drive.gui_live(sup):
                    break
                ctl(sup, "key menu")
                wait_for(lambda: not drive.gui_live(sup), 10.0)
            time.sleep(2.0)
        drive.open_app(sup, app)
        time.sleep(3.0)
        leave_and_return(sup, app, 12.0, dice)
    except RuntimeError as exc:  # Wrong, Behind, and what drive says
        return str(exc)
    return ""
