#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""A person at the simulator: `nbt-sim up` in its window, used with the keyboard and the mouse
alone, on displays of the tests' own (Xvfb).

    tests/verify_app.py [evo|nbt|entrynav2 ...]      (default: the units set up here, side by side)

Per unit: the first start boots and saves; the window shows the unit's picture; every key works
the controller; iDrive's menus open and close; NBT Manager is opened from its entry, an
application installed (dropped on the window, confirmed with the keys), started, and left with BACK
held; the window's cross ends all of it. The next start is there in seconds, with the same
picture, the PC's time, a clean disk and sound; a second one beside it is refused; one whose saved
start is damaged boots again; Ctrl+C ends it.

EntryNav2 needs a release for its manager part (NBT_SIM_ENTRYNAV2_RELEASE, or one downloaded)
and has no applications yet. tests/verify_window.py has the window alone."""
from __future__ import annotations

import glob
import os
import re
import signal
import subprocess
import sys
import tempfile
import time

from simtest import (ROOT, NbtLock, changed, check, newest_release, read_bmp, side_by_side, ssh_ok, ssh_rc, wait_until,
                     wav_tone)
from xwindow import Desktop

from nbtsim import catalog, drive, paths
from nbtsim.gpu import gpu_rpc
from nbtsim.phone import SimPhone, ctl
from nbtsim.qemu import SimSupervisor
from nbtsim.targets import get_target

PROFILE, PORT = "verify-app", 90
SMOKE = {
    "evo": "/opt/mm/bin/audioconn -b 0xb8; LD_LIBRARY_PATH=/opt/mm/lib:$LD_LIBRARY_PATH audio-smoke 1 1000; "
           "/opt/mm/bin/audioconn -r 0xb8",
    "nbt": "audio-smoke 1 1000",
    "entrynav2": "/nbt-sim/bin/audio-smoke entertainment 1000",
}
# What each key changes in what the car's controller last said: its counter (or that of its reports), or a pressed key.
STEPS = ("Down", "Up", "Enter", "Space", "Right", "Left", "Shift+Up", "Shift+Down")
HELD = {"Backspace": 1, "Esc": 1, "Home": 0, "m": 0, "o": 2}


# NBT_SIM_CACHE=<folder>: images of its own, where they are.
CACHE = {unit: root for unit in ("evo", "nbt", "entrynav2") for root in [os.environ.get("NBT_SIM_CACHE", "")]
         if root and paths.has_image(unit, root)}


def cache_option(unit: str) -> list[str]:
    return ["--cache-root", CACHE[unit]] if unit in CACHE else []


def release_of(unit: str) -> str:
    return os.environ.get({"evo": "NBT_SIM_EVO_RELEASE", "nbt": "NBT_SIM_X86_RELEASE",
                           "entrynav2": "NBT_SIM_ENTRYNAV2_RELEASE"}[unit]) or newest_release(unit) or ""


def sample(unit: str) -> str:
    """The package of an application that has a picture at once and asks nothing."""
    name = "snes9x" if unit == "entrynav2" else "doom"  # that one's runner needs a newer Doom
    try:
        found = catalog.packages(unit, [name])
    except OSError:  # no network: what is there
        found = sorted(p for p in glob.glob(os.path.join(catalog.APPS, f"{name}-*.nbt"))
                       if p.endswith("-x86.nbt") == (unit == "nbt"))
    return found[-1] if found else ""


def app_id(package: str) -> str:
    return re.sub(r"-\d.*", "", os.path.basename(package))


class Window:
    """One `nbt-sim up`, from its start until its window is closed."""

    def __init__(self, unit: str, desktop: Desktop, folder: str, *more: str) -> None:
        target = get_target(unit)
        self.unit, self.desktop = unit, desktop
        # Only its paths and ports: the unit itself is the other process's.
        self.sup = SimSupervisor(target=target, profile=PROFILE, cache_root=CACHE.get(unit), ssh_port=target.default_ssh_port + PORT)
        self.log = tempfile.mkstemp(suffix=".log", dir=folder)[1]
        self.shot = os.path.join(folder, "screen.bmp")
        self.begun = time.monotonic()
        self.idrive = paths.unit_has_idrive(unit)
        # Sound that plays for the tests alone.
        self.wav = os.path.join(folder, "sound.wav")
        env = dict(os.environ, DISPLAY=desktop.name, SDL_VIDEODRIVER="x11", SDL_AUDIODRIVER="dummy",
                   NBT_SIM_AUDIODEV=f"wav,path={self.wav}", PYTHONFAULTHANDLER="1")
        env.pop("WAYLAND_DISPLAY", None)
        command = [os.path.join(ROOT, "bin", "nbt-sim"), "--target", unit, *cache_option(unit), "up", "--profile", PROFILE, "--ssh-port",
                   str(self.sup.ssh_port), *more]
        if release_of(unit):
            command += ["--release", release_of(unit)]
        with open(self.log, "wb") as out:
            self.proc = subprocess.Popen(command, env=env, stdout=out, stderr=out, start_new_session=True)

    def said(self) -> str:
        with open(self.log, encoding="utf-8", errors="replace") as fh:
            return fh.read()

    def up(self, timeout: float) -> float:
        """Seconds until it takes keys."""
        wait_until(lambda: "] ready" in self.said() or self.proc.poll() is not None, timeout, 0.1)
        if "] ready" not in self.said():
            raise AssertionError(f"FAIL: the window is not ready in {timeout:.0f} s:\n{self.said()}")
        self.sup.attached_pid = self.children()[0]
        return time.monotonic() - self.begun

    def children(self) -> list[int]:
        """QEMU and the window: what may not stay behind."""
        found = []
        for name in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open(f"/proc/{name}/cmdline", encoding="utf-8", errors="replace") as fh:
                    words = fh.read().split("\0")
            except OSError:
                continue
            if any(self.sup.run_dir + "/" in word for word in words) and ("qemu" in words[0] or "nbt-sim-gpu" in words[0]):
                found.append((0 if "qemu" in words[0] else 1, int(name)))
        return [pid for _, pid in sorted(found)]

    def rpc(self, **command: str) -> None:
        gpu_rpc(self.sup.gpu_sock, dict(command))

    def picture(self) -> list[bytes]:
        """The panel as the program has it (the window's own: Desktop.picture)."""
        self.rpc(cmd="screenshot", path=self.shot)
        return read_bmp(self.shot)[2]

    def loud(self) -> int:
        """Frames of sound heard so far."""
        if self.sup.target.qemu_sound:
            return wav_tone(self.wav)[1]
        return int(gpu_rpc(self.sup.gpu_sock, {"cmd": "audio"}).get("loud_frames", 0))

    def controller(self) -> dict[str, list[str]]:
        """What the car's controller last said, by function."""
        said = ssh_ok(self.sup, f"{self.sup.target.controller} ctl status").upper()
        found = {m[1]: m[2].split() for m in re.finditer(r"E5\.0[13](?: FN)? (C\w\w): ([0-9A-F ]+)", said)}
        return dict(found, count=re.findall(r"CONTROLLER REPORTS (\d+)", said))

    def pressed(self) -> list[int]:
        """The keys (0 MENU, 1 BACK, 2 OPTION) held on the unit."""
        said = self.controller()
        if self.unit == "nbt":
            button = said.get("C20", ["00"] * 7)
            return [key for key in range(3) if button[3] == "01" and int(button[6], 16) == 1 << key]
        return [key for key, state in enumerate(said.get("C47", [])[:3]) if state != "00"]

    def pushed(self) -> bool:
        """The knob is held down."""
        said = self.controller()
        if self.unit == "nbt":
            button = said.get("C20", ["00"] * 7)
            return button[3] == "01" and button[5] == "1E"
        return said.get("C46", ["00"] * 8)[3] != "00"

    def ended(self) -> int:
        """Its exit status; one that does not end says where it is."""
        try:
            return self.proc.wait(30)
        except subprocess.TimeoutExpired:
            left = self.children()
            self.proc.send_signal(signal.SIGABRT)
            self.proc.wait(10)
            for pid in left:
                os.kill(pid, signal.SIGKILL)
            raise

    def end(self) -> int:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
        return self.ended()


def every_key(window: Window) -> None:
    desktop = window.desktop
    for keys in STEPS:
        before = window.controller()
        desktop.window()
        desktop.type(keys)
        check(wait_until(lambda: window.controller() != before, 5.0, 0.1), f"{keys} reaches the unit")
    for keys, key in HELD.items():
        if not window.idrive:  # without it on the screen MENU opens the manager instead
            drive.open_manager(window.sup)
            desktop.window()
        desktop.key(keys, True)
        there = wait_until(lambda: window.pressed() == [key], 5.0, 0.1)
        desktop.key(keys, False)
        check(there and wait_until(lambda: window.pressed() == [], 5.0, 0.1), f"{keys} is held on the unit as long as here")
    desktop.window()
    desktop.key("Enter", True)
    there = wait_until(window.pushed, 5.0, 0.1)
    if window.unit != "nbt":  # there a turn is a report of its own
        desktop.type("Down")
        time.sleep(0.5)
        there = there and window.pushed()
    desktop.key("Enter", False)
    check(there and wait_until(lambda: not window.pushed(), 5.0, 0.1), "Enter too, also while the knob is turned")


class Hands:
    """What drive.py does with the controller, done with the keyboard at the window instead."""

    KEYS = {"push": "Enter", "tilt up": "Shift+Up", "tilt down": "Shift+Down", "tilt left": "Left", "tilt right": "Right",
            "key back": "Backspace", "key menu": "m", "key option": "o"}

    def __init__(self, desktop: Desktop) -> None:
        self.desktop = desktop

    def __call__(self, sup: SimSupervisor, command: str) -> None:
        self.desktop.window()
        if command.startswith("turn "):
            steps = int(command[5:])
            for _ in range(abs(steps)):
                self.desktop.type("Down" if steps > 0 else "Up")
        elif command.split()[-1] in ("down", "up") and command.startswith("key "):
            self.desktop.key(self.KEYS[command.rsplit(" ", 1)[0]], command.endswith(" down"))
        else:
            self.desktop.type(self.KEYS[command])
        time.sleep(0.1)


def menus(window: Window) -> None:
    """iDrive's menus: into one, back, out of it with MENU, and the mouse."""
    desktop, home = window.desktop, window.picture()

    def another(than: list[bytes], what: str, act) -> list[bytes]:
        act()
        check(wait_until(lambda: changed(than, desktop.picture()) > 8000, 10.0), what)
        time.sleep(2.0)
        return desktop.picture()

    inside = another(home, "Enter opens a menu", lambda: desktop.type("Enter"))
    another(inside, "Backspace leaves it", lambda: desktop.type("Backspace"))
    inside = another(home, "a click opens it again", lambda: desktop.button(1))
    another(inside, "m leaves it to the main menu", lambda: desktop.type("m"))
    another(home, "the wheel chooses the next one", lambda: desktop.button(5))


def the_manager(window: Window, app: str) -> None:
    """NBT Manager opened, an application installed, used and left, with the keys alone."""
    sup, desktop = window.sup, window.desktop
    before = desktop.picture()
    drive.open_manager(sup)
    check(drive.gui_live(sup) and (not window.idrive or changed(before, desktop.picture()) > 8000), "NBT Manager opens with the keys")
    if not window.idrive:
        desktop.type("m")
        check(wait_until(lambda: not drive.gui_live(sup), 10.0), "MENU closes it")
        time.sleep(1.0)
        desktop.type("m")
        check(wait_until(lambda: drive.gui_live(sup), 10.0), "MENU opens it again")
        time.sleep(2.0)
    if not app:
        print("NOT CHECKED: an application; there is none for this unit here (tools/app_sweep.py downloads them)", flush=True)
        return
    window.rpc(cmd="input", event=f"drop {app}")
    check(wait_until(lambda: drive.shown_screen(sup) == "review", 60.0), f"{os.path.basename(app)} dropped on the window asks")
    time.sleep(1.0)
    desktop.type("Up")
    desktop.type("Enter")
    check(wait_until(lambda: "nbt: installed" in window.said(), 60.0), "Up and Enter install it")
    check("installed" in desktop.title(), f"the title says so: {desktop.title()}")
    time.sleep(1.5)
    menu = desktop.picture()
    desktop.type("Up")  # Open, beside OK
    desktop.type("Enter")
    check(wait_until(lambda: drive.running(sup, app_id(app)), 20.0), "Open starts it")
    check(wait_until(lambda: changed(menu, desktop.picture()) > 50000, 20.0), "its picture is in the window")
    time.sleep(3.0)
    held = drive.leave_app(sup, lambda: not drive.running(sup, app_id(app)))
    check(wait_until(lambda: not drive.running(sup, app_id(app)), 10.0), f"Backspace held {held:.1f} s leaves it")


def verify(unit: str) -> None:
    target = get_target(unit)
    desktop = Desktop()
    windows: list[Window] = []
    marker = "/var/local/verify-app" if target.os == "linux" else "/var/opt/verify-app"
    drive.ctl = Hands(desktop)  # type: ignore[assignment]  (each unit has a process of its own)

    with tempfile.TemporaryDirectory(prefix="nbt-sim-verify-app-") as folder:
        def window(*more: str) -> Window:
            windows.append(Window(unit, desktop, folder, *more))
            return windows[-1]

        def nothing_left(one: Window) -> bool:
            return wait_until(lambda: not one.children() and not desktop.windows(), 5.0)

        try:
            hasty = window("--boot")
            check(wait_until(lambda: "booting" in hasty.said() and desktop.windows(), 30.0), "the window is there while the unit boots")
            time.sleep(1.0)
            desktop.close_window()
            check(hasty.ended() == 0 and nothing_left(hasty), "closed then, all of it ends at once")
            first = window("--boot")
            booted = first.up(240.0)
            check("saved for the next start" in first.said(), f"the first start boots the unit and saves it ({booted:.0f} s)")
            saved_at = time.time() // 60
            before = first.picture()
            check(changed(before, desktop.picture(), 0) < 6000 and any(any(row) for row in before[100:400]),
                  "the window shows the unit's picture")
            ssh_ok(first.sup, f"echo x > {marker}")
            every_key(first)
            desktop.close_window()
            check(first.ended() == 0 and nothing_left(first), "the window's cross ends it, nothing stays behind")

            while time.time() // 60 == saved_at:  # so that the clock shows whether it was set
                time.sleep(0.5)
            second = window()
            took = second.up(60.0)
            said = second.said()
            check("booting" not in said and "no fast start" not in said and took < 10.0, f"the next one is there in {took:.1f} s")
            time.sleep(1.5)
            points = changed(before, desktop.picture())
            # NBT Manager's own screen has a moving part.
            check(points < (200 if second.idrive else 6000), f"with the same picture ({points} points differ)")
            check(ssh_rc(second.sup, f"test -e {marker}")[0] != 0, "a clean unit: nothing of the session before")

            def time_shown() -> bool:
                now = time.localtime()
                values = ssh_ok(second.sup, f"{target.controller} ctl status").upper()
                return any(" 515:" in line.replace("E0.00", "") and f"{now.tm_hour:02X} {now.tm_min:02X}" in line
                           for line in values.splitlines())

            check(wait_until(time_shown, 5.0), "the car's clock has the PC's time")
            silence = second.loud()
            ssh_ok(second.sup, SMOKE[unit])
            check(wait_until(lambda: second.loud() - silence > 40000, 5.0), "a second of sound is heard")

            third = window()
            check(third.proc.wait(20) == 1 and "already running" in third.said() and second.proc.poll() is None,
                  f"a second start is refused: {third.said().strip()}")
            if second.idrive:
                menus(second)
            if release_of(unit):
                the_manager(second, sample(unit))
            if unit == "nbt":
                titles = second.said().count("then the screen starts again")
                second.rpc(cmd="input", event=f"drop {release_of(unit)}")
                there = second.said().count("rejected")  # not a newer one: refused, as in a car
                check(wait_until(lambda: second.said().count("then the screen starts again") > titles, 5.0)
                      and wait_until(lambda: second.said().count("rejected") > there and (
                          drive.state(second.sup) == drive.MAIN_MENU["nbt"] if second.idrive else drive.gui_live(second.sup)), 60.0),
                      "a release dropped on the window goes to the unit")
            second.proc.send_signal(signal.SIGINT)
            check(second.ended() == 0 and nothing_left(second), "Ctrl+C ends it, nothing stays behind")

            with open(os.path.join(second.sup.run_dir, "snapshot-ready.gl"), "r+b") as fh:
                fh.truncate(10)
            fourth = window()
            again = fourth.up(240.0)
            check("no fast start" in fourth.said() and "saved for the next start" in fourth.said(),
                  f"a damaged one is left and the unit booted ({again:.0f} s)")
            os.kill(fourth.children()[0], signal.SIGKILL)
            check(fourth.ended() == 1 and "the emulator stopped" in fourth.said() and nothing_left(fourth),
                  "an emulator that dies is said, and the window goes with it")
        except BaseException:
            for one in windows:
                print(f"-- {one.said()}", flush=True)
            raise
        finally:
            for one in windows:
                one.end()
            desktop.end()


if __name__ == "__main__":
    sys.exit(side_by_side(__file__, verify, sys.argv[1:],
                          [unit for unit in ("evo", "nbt", "entrynav2") if paths.has_image(unit)], NbtLock))
