# SPDX-License-Identifier: MPL-2.0
"""NBT EVO's iDrive that refuses the manager: back in the car, its welcome screen is on top, and an
application that holds iDrive itself (Android Auto, its phone reconnecting) wants the screen.

iDrive answers none of the manager's focus events then. NBT Manager up to 0.60.0 gave up: the
application's picture was on the panel, and its touch and controller never came ("frozen"). From 0.60.3 on
they come with the picture, whatever iDrive answers.

The same over a screen of iDrive's that is a popup to it, its options panel: from 0.60.2 on the manager gets
iDrive's own handover there, through a popup of its own."""
from __future__ import annotations

import time

from . import drive
from .manager import ssh_rc
from .phone import ctl, wait_for
from .qemu import SimSupervisor

WELCOME = 1171  # CHmiWelcomeActivity
OPTIONS = 2  # the options panel: iDrive refuses focus events over it too
EMPTY, HELD = 50007, 50008  # the manager's own states: on the way, and held
HOLDS = "android-auto"  # the application of the catalog that holds iDrive itself
SWITCHED_ON, AWAKE = "set d1 02 434 5a", "set d1 02 434 63"  # the car's power mode on MOST
OVER, TOUCH = "shown over its screen", "touch taken for its held screen"
POPUP = "popup focus 1"  # the manager's own popup
RAISED = "popup (then open)"  # asked for
INPUT = 3.0  # seconds from the request to the application's touch and controller: 0.5 in the manager, and SSH
ANSWER = 15.0  # seconds: iDrive is asked four times, a second apart


class Wrong(RuntimeError):
    """What did not go as it should."""


def _ask(sup: SimSupervisor, app: str, word: str) -> int:
    """The application's request, as it writes it on its hold channel (no phone in the simulator, for which
    Android Auto would); the sequence."""
    sequence = int(time.time())
    path = f"/dev/shmem/nbt-bridge1-{app}.hold"
    ssh_rc(sup, f"cat > {path}", stdin_data=f"{sequence} {word}\n".encode())
    return sequence


def _answer(sup: SimSupervisor, app: str) -> str:
    """The manager's last answer: its time and `held` or `aside`."""
    return ssh_rc(sup, f"cat /dev/shmem/nbt-bridge1-{app}.hmi 2>/dev/null")[1].strip()


def _popups(sup: SimSupervisor, since: str) -> int:
    """How often the manager's popup was tried: asked for, or shown (a line can be lost as a new log begins)."""
    log = drive.log_since(sup, since)
    return max(log.count(POPUP), log.count(RAISED))


def _lost(sup: SimSupervisor, app: str, since: str) -> bool:
    """The application was told to go aside since then, if only for a moment."""
    return f"application hold {app}: aside" in drive.log_since(sup, since) or not _answer(sup, app).endswith(" held")


def held_past_a_popup(sup: SimSupervisor, app: str) -> None:
    ctl(sup, "key option")
    if not wait_for(lambda: drive.state(sup) == OPTIONS, 10.0):
        raise Wrong(f"iDrive does not show its options panel, but {drive.state(sup)}")
    since, before = drive.log_end(sup), _answer(sup, app)
    _ask(sup, app, "hold")
    if not wait_for(lambda: _answer(sup, app) != before, INPUT, 0.2) or not _answer(sup, app).endswith(" held"):
        raise Wrong(f"{app} asks for the screen over iDrive's options panel and is told {_answer(sup, app)}")
    if not wait_for(lambda: drive.state(sup) == HELD, ANSWER):
        raise Wrong(f"{app} is shown over iDrive's options panel: iDrive did not hand it the screen")
    if not _popups(sup, since):
        raise Wrong("iDrive took the hold over its options panel at once: nothing was tried")
    time.sleep(3.0)
    if _lost(sup, app, since):
        raise Wrong(f"{app} lost the screen as iDrive handed it over: {_answer(sup, app)}")
    _ask(sup, app, "release")
    ctl(sup, "key menu")
    time.sleep(3.0)
    if _popups(sup, since) > 1:
        raise Wrong("the manager's popup came up again")


def let_go_on_the_way(sup: SimSupervisor, app: str) -> None:
    """The application leaves while iDrive is still handing over: iDrive must not stay on the empty screen."""
    ctl(sup, "key option")
    if not wait_for(lambda: drive.state(sup) == OPTIONS, 10.0):
        raise Wrong(f"iDrive does not show its options panel, but {drive.state(sup)}")
    since = drive.log_end(sup)
    _ask(sup, app, "hold")
    wait_for(lambda: RAISED in drive.log_since(sup, since), 5.0, 0.1)
    _ask(sup, app, "release")
    time.sleep(4.0)
    if not wait_for(lambda: drive.state(sup) not in (EMPTY, HELD), 4.0):
        raise Wrong(f"{app} let go while iDrive handed over: iDrive stays on an empty screen")
    ctl(sup, "key menu")
    time.sleep(2.0)


def held_over_welcome(sup: SimSupervisor, app: str) -> None:
    ctl(sup, SWITCHED_ON)
    if not wait_for(lambda: drive.state(sup) == WELCOME, 30.0):
        raise Wrong(f"iDrive does not show its welcome screen, but {drive.state(sup)}")
    since, before = drive.log_end(sup), _answer(sup, app)
    _ask(sup, app, "hold")
    if not wait_for(lambda: _answer(sup, app) != before, INPUT, 0.2):
        raise Wrong(f"{app} asks for the screen over iDrive's welcome screen and gets no answer in {INPUT:.0f} s: no touch, no controller")
    answer = _answer(sup, app)
    if not answer.endswith(" held"):
        raise Wrong(f"{app} asks for the screen over iDrive's welcome screen and is told {answer}")
    if OVER not in drive.log_since(sup, since):
        raise Wrong("iDrive took the hold over its welcome screen: nothing was tried")
    if not wait_for(lambda: TOUCH in drive.log_since(sup, since), 5.0):
        raise Wrong(f"{app} has the screen over iDrive's, without the touch screen")
    ctl(sup, AWAKE)  # the car is on: iDrive goes on to its first screen underneath
    if not wait_for(lambda: drive.state(sup) != WELCOME, 20.0):
        raise Wrong(f"iDrive stays on its welcome screen under {app}")
    time.sleep(3.0)
    if _lost(sup, app, since):  # iDrive may hand it over late: held once more
        raise Wrong(f"{app} lost the screen by itself: {_answer(sup, app)}")
    under = drive.context(sup)
    for step in ("turn 1", "turn 2", "push"):
        ctl(sup, step)
        time.sleep(1.5)
        if drive.context(sup) != under:
            raise Wrong(f"the knob ({step}) over {app} moved iDrive from {under} to {drive.context(sup)}")
    ctl(sup, "key menu")  # the driver's way out
    if not wait_for(lambda: _answer(sup, app).endswith(" aside"), 10.0):
        raise Wrong(f"MENU does not lead from {app} to iDrive")


def check(sup: SimSupervisor, app: str) -> str:
    """The application started and left without a screen, as without its phone; what is wrong ("" nothing)."""
    try:
        if not drive.running(sup, app):
            drive.open_app(sup, app)
        time.sleep(3.0)
        for _ in range(3):
            if not drive.gui_live(sup):
                break
            ctl(sup, "key menu")
            wait_for(lambda: not drive.gui_live(sup), 7.0)
        else:
            raise Wrong(f"the manager stays open over {app}")
        held_past_a_popup(sup, app)
        let_go_on_the_way(sup, app)
        held_over_welcome(sup, app)
    except RuntimeError as exc:
        return str(exc)
    finally:
        _ask(sup, app, "release")
        ctl(sup, AWAKE)
    before = drive.context(sup)
    for step in ("turn 1", "turn -1"):  # the cursor may be at one end of iDrive's list
        ctl(sup, step)
        if wait_for(lambda: drive.context(sup) != before, 5.0):
            return ""
    return f"iDrive does not get the knob back once {app} is away"
