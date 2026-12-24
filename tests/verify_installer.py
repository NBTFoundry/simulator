#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The desktop installer as a person uses it: its real window on a display of its own (Xvfb), read
from the picture (tesseract) and used with the mouse, against a unit without NBT Manager. SSH that
does not answer, Connect and the unit recognised, Install, the restart, NBT Manager opened on the
unit, Update, Collect everything, Remove, Install again. The units side by side, about 3 minutes.

    NBT_SIM_INSTALLER=<nbt-manager-installer> tests/verify_installer.py [evo] [nbt] [entrynav2]

The program is one that carries the manager's key (a downloaded one, or the installer's README) and
needs the internet: it downloads the newest manager itself. Update starts from
NBT_SIM_OLD_EVO_RELEASE / NBT_SIM_OLD_X86_RELEASE / NBT_SIM_OLD_ENTRYNAV2_RELEASE; not tested
without one. NBT_SIM_CACHE, NBT_SIM_HOLD: tests/verify_use.py. NBT_SIM_SAVE_SHOTS=<folder>: the
window after each step."""
from __future__ import annotations

import csv
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from typing import Optional

from simtest import ROOT, NbtLock, check, side_by_side, wait_until
from verify_app import cache_option
from xwindow import Desktop

from nbtsim import drive, paths
from nbtsim.manager import installed_version
from nbtsim.qemu import SimSupervisor
from nbtsim.targets import get_target
from nbtsim.use import load_state

PROFILE, PORT = "verify-installer", 115
NAMES = {"evo": "NBT EVO", "nbt": "NBT", "entrynav2": "EntryNav2"}
OLD = {"evo": "NBT_SIM_OLD_EVO_RELEASE", "nbt": "NBT_SIM_OLD_X86_RELEASE", "entrynav2": "NBT_SIM_OLD_ENTRYNAV2_RELEASE"}
Box = tuple[int, int, int, int]


class Installer:
    """Its window, at twice the size for the reading of it."""

    def __init__(self, program: str, folder: str, name: str, *args: str) -> None:
        self.desktop, self.name, self.shots = Desktop("Installer", "1800x1900"), name, 0
        env = dict(os.environ, DISPLAY=self.desktop.name, HOME=folder, XDG_DATA_HOME=os.path.join(folder, "data"),
                   XDG_CONFIG_HOME=os.path.join(folder, "config"), WINIT_X11_SCALE_FACTOR="2")
        env.pop("WAYLAND_DISPLAY", None)
        self.program = subprocess.Popen([program, *args], env=env, cwd=folder)
        try:
            check(wait_until(lambda: bool(self.desktop.title()), 20.0), "the installer's window opens")
        except BaseException:
            self.end()
            raise
        self.desktop.resize(1790, 1890)
        time.sleep(0.5)

    def end(self) -> None:
        self.program.terminate()
        self.program.wait()
        self.desktop.end()

    def lines(self) -> list[tuple[str, Box]]:
        """Each piece of text the window shows, from the top, and where."""
        rows = self.desktop.picture()
        green = b"".join(row[1::3] for row in rows)
        if sum(green[::997]) < 128 * len(green[::997]):  # light on dark
            green = green.translate(bytes(range(255, -1, -1)))
        picture = b"P5\n%d %d\n255\n" % (len(rows[0]) // 3, len(rows)) + green
        said = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "11", "tsv"], input=picture, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, check=True, env=dict(os.environ, OMP_THREAD_LIMIT="2")).stdout.decode()
        found: dict[tuple[str, ...], tuple[str, Box]] = {}
        for word in csv.DictReader(io.StringIO(said), delimiter="\t", quoting=csv.QUOTE_NONE):
            if not (word["text"] or "").strip():
                continue
            key = (word["block_num"], word["par_num"], word["line_num"])
            x, y = int(word["left"]), int(word["top"])
            box = (x, y, x + int(word["width"]), y + int(word["height"]))
            if key in found:
                text, old = found[key]
                found[key] = (f"{text} {word['text']}",
                              (min(old[0], box[0]), min(old[1], box[1]), max(old[2], box[2]), max(old[3], box[3])))
            else:
                found[key] = (word["text"], box)
        return sorted(found.values(), key=lambda line: line[1][1])

    def text(self) -> str:
        return "\n".join(text for text, _ in self.lines())

    def shot(self, what: str) -> None:
        folder = os.environ.get("NBT_SIM_SAVE_SHOTS")
        if folder:
            os.makedirs(folder, exist_ok=True)
            self.shots += 1
            rows = self.desktop.picture()
            name = re.sub(r"\W+", "-", what).strip("-").lower()
            with open(os.path.join(folder, f"{self.name}-{self.shots:02d}-{name}.ppm"), "wb") as fh:
                fh.write(b"P6\n%d %d\n255\n" % (len(rows[0]) // 3, len(rows)) + b"".join(rows))

    def says(self, what: str, timeout: float = 20.0, unless: str = "") -> str:
        """All it shows, once `what` (an expression) is there; not when `unless` comes instead."""
        seen = [""]

        def there() -> bool:
            seen[0] = " ".join(self.text().split())
            return bool(re.search(what, seen[0]) or (unless and re.search(unless, seen[0])))

        ok = wait_until(there, timeout) and bool(re.search(what, seen[0]))
        self.shot(what[:40])
        check(ok, f"the window says “{what}”" if ok else f"the window says “{what}”; it shows: {self.text()}")
        return seen[0]

    def find(self, what: str, last: bool = False) -> Optional[Box]:
        found = [box for text, box in self.lines() if re.fullmatch(what, text)]
        return (found[-1] if last else found[0]) if found else None

    def click(self, what: str, last: bool = False, column: str = "", timeout: float = 10.0) -> None:
        """On the text `what`, or on the field in its line, right of the names' `column`."""
        place: list[Box] = []

        def there() -> bool:
            box = self.find(what, last)
            if box:
                place[:] = [box]
            return bool(box)

        check(wait_until(there, timeout), f"click on “{what}”" if place else f"“{what}” is there to click; it shows: {self.text()}")
        x0, y0, x1, y1 = place[0]
        beside = self.find(column) if column else None
        self.desktop.button(1, at=(beside[2] + 60 if beside else (x0 + x1) // 2, (y0 + y1) // 2))
        time.sleep(0.3)

    def fill(self, field: str, value: str, secret: bool = False) -> None:
        self.click(field, column="Username")
        self.desktop.type("Ctrl+a")
        self.desktop.write(value)
        if not secret:
            check(wait_until(lambda: value in self.text(), 5.0), f"{field}: {value}")

    def answer(self, button: str) -> None:
        """A question is open: its button, the lowest of that name."""
        self.click(button, last=True)


def connect(window: Installer, unit: str) -> None:
    """The unit recognised, whatever was chosen before; its release is there for the next step."""
    window.click("Connect")
    said = window.says("The head unit responded|Head unit coding|App Manager", 30.0, unless="Enable SSH|could not|failed")
    check("reported an error" not in said, "without an error")


def install(window: Installer) -> None:
    window.click("Install")
    said = window.says(r"Clean up before installing\?|Restart the head unit\?", 90.0, unless="failed|reported an error")
    if "Clean up before" in said:  # the unit's image came with another plugin
        window.answer("Clean up & install")


def restart(window: Installer, sup: SimSupervisor) -> None:
    """The question after an installation, answered."""
    window.says(r"Restart the head unit\?", 90.0, unless="failed|reported an error")
    time.sleep(0.5)
    state = os.path.join(sup.run_dir, "state.json")

    def ready() -> bool:
        with open(state, encoding="utf-8") as fh:
            return bool(json.load(fh)["ready"])

    window.answer("Restart the head unit")
    said = window.says("Disconnected while iDrive restarts", 20.0, unless="reported an error")
    check("reported an error" not in said, "the restart is not called an error")
    check(wait_until(lambda: not ready(), 60.0) and wait_until(ready, 180.0, 1.0), "the unit restarted, its iDrive is back")


def manager_opens(sup: SimSupervisor, version: str) -> None:
    check(drive.has_manager(sup), "NBT Manager is on the unit")
    drive.open_manager(sup)
    check(drive.gui_live(sup) and installed_version(sup) == version, f"NBT Manager {version} opens from iDrive's menu")
    drive.ctl(sup, "key menu")
    wait_until(lambda: not drive.gui_live(sup), 20.0)


def use(program: str, unit: str, sup: SimSupervisor, folder: str) -> None:
    name = NAMES[unit]
    old = os.environ.get(OLD[unit], "")

    def window_for(*release: str) -> Installer:
        window = Installer(program, folder, unit, *release)
        windows.append(window)
        window.says("Sends NBT Manager", 90.0)
        window.click(r"\W*Connection settings")
        window.fill("Address", "127.0.0.1")
        window.fill("Port", str(sup.ssh_port))
        if unit == "entrynav2":  # every one has another: the owner's
            window.fill("Password", sup.target.default_ssh_password, secret=True)
        return window

    windows: list[Installer] = []
    try:
        window = window_for(*([old] if old else []))
        if not old:
            window.fill("Port", "9")  # nothing listens there
            window.click("Connect")
            window.says(r"Enable SSH\?|Enabling it", 60.0)
            window.answer("Cancel")
            window.says("enabling it was declined", 20.0)
            window.fill("Port", str(sup.ssh_port))
        connect(window, unit)
        said = window.says(rf"Sends NBT Manager .*Install and Update now send NBT Manager [\d.]+ (\(beta\) )?for the {name}\b", 90.0)
        version = re.search(r"Sends NBT Manager (\d+\.\d+\.\d+)", said)
        assert version, said
        newest = version[1]
        install(window)
        restart(window, sup)
        manager_opens(sup, version[1])
        if old:
            windows.pop().end()
            window = window_for()
            connect(window, unit)
            window.click("Update")
            said = window.says("Update staged", 90.0, unless="failed|error|rejected")
            newer = re.search(r"Sends NBT Manager (\d+\.\d+\.\d+)", said)
            assert newer and newer[1] != version[1], said
            newest = newer[1]
            time.sleep(1.0)
            if "Restart the head unit?" in window.text():  # iDrive's part changed too
                restart(window, sup)
                connect(window, unit)
            drive.open_manager(sup)
            check(wait_until(lambda: installed_version(sup) == newer[1], 40.0, 1.0) and drive.gui_live(sup),
                  f"opened, NBT Manager is {newer[1]}, it was {version[1]}")
            drive.ctl(sup, "key menu")
            wait_until(lambda: not drive.gui_live(sup), 20.0)
        else:
            connect(window, unit)
            print("NOT TESTED: Update, no older release is given", flush=True)
        window.click(r"\W*Test tools")
        window.click("Collect everything")
        window.says("[Ss]aved", 60.0, unless="failed|error")
        window.click("Remove NBT Manager.*")
        window.answer("Remove everything")
        window.says("were removed", 60.0, unless="failed|error")
        check(not drive.has_manager(sup), "nothing of NBT Manager is left")
        install(window)
        restart(window, sup)
        manager_opens(sup, newest)
    except BaseException:
        for window in windows[-1:]:
            window.shot("failed")
        raise
    finally:
        for window in windows:
            window.end()


def verify(unit: str) -> None:
    target = get_target(unit)
    port = target.default_ssh_port + PORT
    command = [os.path.join(ROOT, "bin", "nbt-sim")]
    here = ["--target", unit, *cache_option(unit), "--profile", PROFILE]
    subprocess.run([*command, "up", *here, "--ssh-port", str(port), "--boot", "--release", "none", "--headless", "-d"], check=True)
    root = paths.image_root(unit)
    state = load_state(unit, PROFILE, root)
    assert state
    sup = SimSupervisor.attached(target, PROFILE, root, state)
    try:
        with tempfile.TemporaryDirectory(prefix="nbt-sim-installer-") as folder:
            use(os.path.abspath(os.environ["NBT_SIM_INSTALLER"]), unit, sup, folder)
    finally:
        if not os.environ.get("NBT_SIM_HOLD"):
            subprocess.run([*command, "down", *here], check=False)


def main() -> int:
    if not os.access(os.environ.get("NBT_SIM_INSTALLER", ""), os.X_OK):
        print(__doc__, file=sys.stderr)
        return 2
    return side_by_side(__file__, verify, sys.argv[1:],
                        [unit for unit in ("evo", "nbt", "entrynav2") if paths.has_image(unit)], NbtLock)


if __name__ == "__main__":
    sys.exit(main())
