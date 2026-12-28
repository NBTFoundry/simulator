# SPDX-License-Identifier: MPL-2.0
"""What the car puts over an application, as while driving: reverse gear with iDrive's parking
screen, a telephone call, a spoken prompt. The application waits meanwhile and comes back by itself,
with its picture, its sound and what it writes on the instrument cluster."""
from __future__ import annotations

import contextlib
import re
import time
from typing import Callable, Iterator

from . import drive
from .manager import ssh_rc
from .phone import SimPhone, ctl, wait_for
from .qemu import SimSupervisor

# iDrive's screens (states), where its trace says them.
PARKING, RINGING, IN_CALL = {"evo": 692, "nbt": 867}, {"evo": 510, "nbt": 517}, {"evo": 508, "nbt": 2143}
NATIVE_AUDIO = f"{drive.ROOT}/manager/native-audio"
IDRIVE_TRACE = "/tmp/hmi-trace.log"
PROMPT = "[EAudioSource] 91 for [EAudioClass] 4"  # guidance, as iDrive names it reading the car's connections
PROMPT_BEGINS, PROMPT_ENDS = f"New {PROMPT} detected", f"Old {PROMPT} was removed"
GAUGES, CLUSTER, RPM = "gauges", "/tmp/sim-kombi", 3000  # the application that writes on the cluster (guest/common/sim_kombi.c)
NO_STATUS = "guidance active or unknown"
ENDED = "ended as it came back"
AWAY = re.compile(r"^(\d+)\.\d+ .* away (\d+) ms", re.M)
LEAVES, RETURNS = 40.0, 90.0  # seconds, waited in full only when something is wrong: a busy PC makes the unit slow


class Wrong(RuntimeError):
    """What did not go as it should."""


def _shows(sup: SimSupervisor, screens: dict[str, int], what: str) -> None:
    wanted = screens.get(sup.target.id)
    if wanted and not wait_for(lambda: drive.state(sup) == wanted, LEAVES, 0.3):
        raise Wrong(f"{what}: iDrive shows {drive.state(sup)}, not its screen for it ({wanted})")


def _off(sup: SimSupervisor, app: str, what: str) -> None:
    if not wait_for(lambda: not drive.gui_live(sup), LEAVES, 0.3):
        raise Wrong(f"{what}: {app} keeps the screen")
    if not drive.running(sup, app):
        raise Wrong(f"{what}: {app} ended")


def _back(sup: SimSupervisor, app: str, what: str, over: str, sound: Callable[[], int]) -> None:
    """By itself, on the screen and heard, once the car says `over`."""
    since = drive.log_end(sup)
    ctl(sup, over)

    def shown() -> bool:
        said = drive.log_since(sup, since)
        return drive.gui_live(sup) and f"handing the panel to {app}" in said

    if not wait_for(shown, RETURNS, 0.5):
        raise Wrong(f"after {what}: {app} {'does not come back' if drive.running(sup, app) else 'has ended'}")
    time.sleep(3.0)
    if not drive.running(sup, app):
        last = ssh_rc(sup, f"cat {drive.ROOT}/state/{app}/output.log 2>/dev/null")[1].strip().splitlines()[-2:]
        raise Wrong(f"after {what}: {app} {ENDED}: {' / '.join(last)}")
    if not drive.gui_live(sup):
        raise Wrong(f"after {what}: {app} came back and left the screen again")
    before = sound()
    if before and not wait_for(lambda: sound() > before, 15.0, 0.5):
        raise Wrong(f"after {what}: {app} came back without its sound")


def reverse(sup: SimSupervisor, app: str, sound: Callable[[], int]) -> None:
    ctl(sup, "reverse on")
    try:
        _off(sup, app, "reverse gear")
        _shows(sup, PARKING, "reverse gear")
        time.sleep(2.0)
    except RuntimeError:
        ctl(sup, "reverse off")
        raise
    _back(sup, app, "reverse gear", "reverse off", sound)


def call(sup: SimSupervisor, app: str, sound: Callable[[], int], answered: bool) -> None:
    """A call: the caller gives up, or it is accepted on iDrive's screen and ended."""
    what = "a call" if answered else "a missed call"
    ctl(sup, "call ring Anna")
    try:
        _off(sup, app, what)
        _shows(sup, RINGING, what)
        time.sleep(1.5)
        if answered:
            ctl(sup, "push")  # Accept, where iDrive's cursor is
            _shows(sup, IN_CALL, what)
            time.sleep(2.0)
    except RuntimeError:
        ctl(sup, "call end")
        raise
    _back(sup, app, what, "call end", sound)


@contextlib.contextmanager
def setting(sup: SimSupervisor, path: str, value: str) -> Iterator[None]:
    """One of the manager's settings, a word in a file of its own, then as it was."""
    kept = ssh_rc(sup, f"cat {path} 2>/dev/null")
    ssh_rc(sup, f"umask 077; cat > {path}", stdin_data=f"{value}\n".encode())
    try:
        yield
    finally:
        ssh_rc(sup, f"cat > {path}" if kept[0] == 0 else f"rm -f {path}", stdin_data=kept[1].encode())


def guidance(sup: SimSupervisor, app: str, sound: Callable[[], int]) -> None:
    """NBT EVO: prompts over the application, which stays; iDrive hears each begin and end (it lowers
    the music in between, and turns the prompts' volume)."""
    def told(line: str) -> int:
        return ssh_rc(sup, f"cat {IDRIVE_TRACE}", timeout=60.0)[1].count(line)

    for turn in ("a prompt", "a second prompt"):
        for word, line, end in (("on", PROMPT_BEGINS, "begin"), ("off", PROMPT_ENDS, "end")):
            before = told(line)
            ctl(sup, f"guidance {word}")
            if not wait_for(lambda: told(line) > before, 10.0, 0.5):
                raise Wrong(f"{turn}: iDrive does not hear it {end}")
            time.sleep(1.0)
    before = sound()
    if not drive.gui_live(sup) or not drive.running(sup, app):
        raise Wrong(f"prompts took {app} off the screen")
    if before and not wait_for(lambda: sound() > before, 15.0, 0.5):
        raise Wrong(f"after prompts: no sound from {app}")


def guidance_native(sup: SimSupervisor, app: str, sound: Callable[[], int]) -> None:
    """With Settings > Native audio, read as an application starts: its sound takes the place of the
    driver's music, which the manager's shim keeps from iDrive."""
    drive.leave_app(sup, lambda: not drive.running(sup, app))
    with setting(sup, NATIVE_AUDIO, "media"):
        drive.open_app(sup, app)
        time.sleep(4.0)
        try:
            guidance(sup, app, sound)
        except Wrong as exc:
            raise Wrong(f"with Native audio, {exc}") from exc


def stood_still(log: str) -> bool:
    """The manager's log says that its processes had no time, a second or more, again and again."""
    return len({int(when) for when, away in AWAY.findall(log) if int(away) >= 1000}) >= 5


def end_services(sup: SimSupervisor) -> None:
    """The applications' background services ended. One that writes to the car's displays itself
    (Compass on the head-up display) keeps the cluster for itself: the manager's rule (hud-bridge.md)."""
    def hosts() -> list[str]:
        listing = ssh_rc(sup, "ps -ef" if sup.target.os == "linux" else "pidin -f a arg", timeout=30.0)[1]
        return services(listing)

    pids = hosts()
    if pids:
        ssh_rc(sup, f"kill {' '.join(pids)}")
        if not wait_for(lambda: not hosts(), 15.0, 1.0):
            raise Wrong("cluster: a background service does not end")


def services(listing: str) -> list[str]:
    """The processes that run an application's background service, from the unit's list."""
    return [next(word for word in line.split() if word.isdigit()) for line in listing.splitlines()
            if re.search(r"/worker --service(-auto)? ", line)]


def cluster(sup: SimSupervisor, phone: SimPhone) -> list[str]:
    """NBT EVO and EntryNav2, in a car that takes text on its cluster: Gauges writes RPM and gear
    there, takes them off as iDrive takes the screen, and writes again as it comes back."""
    def says(text: str) -> bool:
        return ssh_rc(sup, f"cat {CLUSTER}")[1].strip().startswith(text) if text else \
            not ssh_rc(sup, f"cat {CLUSTER}")[1].strip()

    def wait(text: str, what: str) -> None:
        if not wait_for(lambda: says(text), 15.0, 0.5):
            raise Wrong(f"cluster: {what}: it shows '{ssh_rc(sup, f'cat {CLUSTER}')[1].strip()}'")

    def switch(value: str) -> None:
        if phone.request("POST", "/v1/settings/set", f"{GAUGES}\thud\t{value}\n".encode())[1].strip() != b"OK":
            raise Wrong(f"cluster: the phone cannot set Gauges' display text {value}")

    def through(what: str, over: str, end: str) -> None:
        ctl(sup, over)
        try:
            wait("", f"during {what}")
        finally:
            ctl(sup, end)
            wait_for(lambda: drive.gui_live(sup), RETURNS, 0.5)
        wait(shows, f"after {what}")

    shows = f"{RPM} RPM"
    ctl(sup, f"rpm {RPM}")
    try:
        end_services(sup)
        with setting(sup, f"{drive.ROOT}/manager/hud", "g30"):
            drive.open_manager(sup)  # it answers the phone
            switch("on")
            try:
                drive.open_app(sup, GAUGES)
                wait(shows, "nothing from Gauges")
                for what, over, end in (("reverse gear", "reverse on", "reverse off"), ("a call", "call ring", "call end")):
                    since = drive.log_end(sup)
                    try:
                        through(what, over, end)
                    except Wrong:
                        # iDrive says for a moment that it has no guidance status (this car has no navigation
                        # computer), and the manager lets its text be: a new one is then not shown any more.
                        if NO_STATUS not in drive.log_since(sup, since):
                            raise
                        ssh_rc(sup, f"touch {CLUSTER}.again")
                        time.sleep(1.0)
                        through(what, over, end)
            finally:
                if drive.running(sup, GAUGES):
                    drive.leave_app(sup, lambda: not drive.running(sup, GAUGES))
                drive.open_manager(sup)
                switch("off")
    except RuntimeError as exc:
        return [str(exc)]
    finally:
        ctl(sup, "rpm 0")
    return []


def again(sup: SimSupervisor, app: str, sound: Callable[[], int] = lambda: 0, times: int = 6) -> list[str]:
    """Reverse gear over it again and again; what is wrong. NBT's display takes a frame in one long call,
    and only a pause that falls into one ended the application (NBT Manager up to 0.57.4: 5 of 12)."""
    return _each(sup, app, [lambda: reverse(sup, app, sound)] * times)


def check(sup: SimSupervisor, app: str, sound: Callable[[], int] = lambda: 0) -> list[str]:
    """Each of them over the application; what is wrong. `sound`: loud frames heard so far."""
    steps: list[Callable[[], None]] = [lambda: reverse(sup, app, sound), lambda: call(sup, app, sound, False),
                                       lambda: call(sup, app, sound, True)]
    if sup.target.id == "evo":
        steps += [lambda: guidance(sup, app, sound), lambda: guidance_native(sup, app, sound)]
    return _each(sup, app, steps)


def _each(sup: SimSupervisor, app: str, steps: list[Callable[[], None]]) -> list[str]:
    """The steps with the application on the panel, which is then left; what is wrong."""
    wrong = []
    for step in steps:
        try:
            if not (drive.running(sup, app) and drive.gui_live(sup)):
                drive.open_app(sup, app)
                time.sleep(4.0)
            step()
        except RuntimeError as exc:  # Wrong, Behind, and what drive says
            wrong.append(str(exc))
    if drive.running(sup, app):
        if not drive.gui_live(sup):
            drive.open_app(sup, app)
        drive.leave_app(sup, lambda: not drive.running(sup, app))
    return wrong
