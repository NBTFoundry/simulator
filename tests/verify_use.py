#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Every command of `nbt-sim` as a script or an agent uses it, without a window: a unit started
and stopped, NBT Manager opened, an application installed, opened and left, the controller, logs,
pictures, snapshots, and what is said when something is wrong. The units side by side, on a
profile and ports of their own; 2 to 4 minutes.

    tests/verify_use.py [evo] [nbt] [entrynav2]      (default: the units set up here)

NBT_SIM_CACHE=<folder>: images from there. The releases: NBT_SIM_EVO_RELEASE, NBT_SIM_X86_RELEASE,
NBT_SIM_ENTRYNAV2_RELEASE, else the newest downloaded. NBT_SIM_HOLD=1: a unit whose test failed goes on running."""
from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

from simtest import LAUNCHER, NbtLock, ROOT, check, read_bmp, side_by_side, wait_until
from verify_app import app_id, cache_option, release_of, sample

from nbtsim import drive, paths
from nbtsim.phone import SimPhone
from nbtsim.qemu import SimSupervisor
from nbtsim.targets import get_target
from nbtsim.use import load_state

PROFILE, PORT = "verify-use", 95  # beside the test of the window


class Cli:
    def __init__(self, unit: str) -> None:
        self.unit = unit
        self.port = get_target(unit).default_ssh_port + PORT

    def run(self, command: str, *args: str, timeout: float = 240.0, path: str = "") -> tuple[int, str, float]:
        """Exit status, all it said, seconds."""
        env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
        if path:
            env["PATH"] = path + ":" + env["PATH"]
        begun = time.monotonic()
        done = subprocess.run([os.path.join(ROOT, "bin", "nbt-sim"), command, "--target", self.unit, *cache_option(self.unit),
                               "--profile", PROFILE, *args], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, timeout=timeout)
        return done.returncode, done.stdout.decode(errors="replace").strip(), time.monotonic() - begun

    def ok(self, command: str, *args: str, says: str = "", what: str = "") -> str:
        rc, said, took = self.run(command, *args)
        shown = said.splitlines()[-1][:160] if said else ""
        check(rc == 0 and says in said, f"{what or ' '.join([command, *args])} ({took:.1f} s): {shown if rc == 0 else said}")
        return said

    def no(self, command: str, *args: str, says: str, path: str = "") -> None:
        rc, said, _ = self.run(command, *args, path=path)
        check(rc == 1 and says in said and "Traceback" not in said, f"{' '.join([command, *args])} is refused: {said[:300]}")

    def up(self, *args: str) -> None:
        self.ok("up", "--headless", "-d", "--ssh-port", str(self.port), *args, says="ready",
                what=" ".join(["up --headless -d", *args]))


def controller(sim: Cli, folder: str) -> None:
    def status() -> str:
        return sim.run("ctl", "status")[1]

    for words in ("turn 2", "turn -2", "push", "tilt up", "tilt down", "tilt left", "tilt right", "option", "menu", "back"):
        before = status()
        rc, said, _ = sim.run("ctl", *words.split())
        check(rc == 0 and not said and status() != before, f"ctl {words}: {said or 'the car reports it'}")
    for key in ("push", "back", "menu", "option"):
        rc, said, took = sim.run("ctl", "hold", key, "1")
        check(rc == 0 and not said and took >= 1.0, f"ctl hold {key} 1 {said}")
    check(sim.run("ctl", "menu", "wait", "1", "turn", "1", "turn", "-1")[0] == 0, "ctl takes several steps at once")
    if sim.unit != "evo":
        sim.no("ctl", "tap", "700", "270", says="has no touch screen here")
    elif paths.unit_has_idrive("evo"):
        sim.ok("ctl", "menu", "wait", "2")
        before = picture(sim, folder, "untouched")
        sim.ok("ctl", "tap", "1100", "300", "wait", "3", what="a tap on My Vehicle")
        check(picture(sim, folder, "touched") != before, "iDrive follows the finger")
        sim.ok("ctl", "menu", "wait", "2")
    sim.no("ctl", "turn", says="not a step for the controller")
    sim.no("ctl", "push", "jump", says="not a step for the controller")


def picture(sim: Cli, folder: str, name: str) -> list[bytes]:
    path = os.path.join(folder, f"{name}.bmp")
    sim.ok("screenshot", path)
    return read_bmp(path)[2]


def verify(unit: str) -> None:
    sim, target = Cli(unit), get_target(unit)
    with tempfile.TemporaryDirectory(prefix="nbt-sim-verify-use-") as folder:
        sim.no("status", says="is not running")
        sim.no("open", says="Start it: nbt-sim up")
        qemu = os.path.join(folder, target.qemu_bin)
        with open(qemu, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho 'this emulator does not run'\nexit 1\n")
        os.chmod(qemu, 0o755)
        sim.no("up", "--headless", "--boot", "--ssh-port", str(sim.port), says="this emulator does not run", path=folder)
        sim.no("up", "--headless", "-d", "--release", "/nowhere.nbtr", says="no such release")
        try:
            use(sim, folder)
        except BaseException:
            print(sim.run("log", "manager", "-n", "30")[1], flush=True)
            if not os.environ.get("NBT_SIM_HOLD"):
                sim.run("down")
            raise
        sim.run("down")


def use(sim: Cli, folder: str) -> None:
    """The refused second start comes first: what follows shows that it left the unit alone."""
    unit = sim.unit
    sim.up("--boot", "--release", "none")
    sim.no("up", "--headless", "--ssh-port", str(sim.port), says="already running")
    state = json.loads(sim.ok("status"))
    check(state["ready"] and state["ssh_port"] == sim.port and state["qmp_status"]["status"] == "running", "status tells how to reach it")
    sim.ok("ssh", "echo hello", says="hello")
    check(sim.run("ssh", "exit 3")[0] == 3, "ssh gives the command's exit status")
    first = picture(sim, folder, "first")
    check(any(any(row) for row in first), "and there is a picture")
    png = os.path.join(folder, "panel.png")
    sim.ok("screenshot", png)
    with open(png, "rb") as fh:
        check(fh.read(4) == b"\x89PNG", "a PNG too")
    check(sim.ok("log", "system"), "the system has a log")
    controller(sim, folder)
    if paths.unit_has_idrive(unit):
        lines = len(sim.ok("log", "idrive", what="log idrive").splitlines())
        check(lines > 100 and len(sim.run("log", "idrive")[1].splitlines()) >= lines, f"{lines} lines, and there again the next time")
    sim.no("install", os.path.join(ROOT, "README.md"), says="neither an application")
    sim.no("install", "/nowhere.nbt", says="no such file")
    sim.no("install", "no-such-app", says="neither a file nor an application")
    sim.no("open", says="no NBT Manager on this unit")

    if release_of(unit):
        manager(sim, folder)
    refused = json.loads(sim.ok("status"))["gpu"]["gl_refused"]
    check(refused == 0, f"all that was drawn was understood (refused: {refused})")
    sim.ok("snapshot", "save", "here")
    sim.ok("snapshot", "list", says="here")
    after = "/var/local/after" if unit == "entrynav2" else "/var/opt/after"
    sim.ok("ssh", f"echo x > {after}")
    sim.ok("snapshot", "load", "here")
    sim.ok("ssh", f"test ! -e {after}", what="the snapshot has the unit as it was")
    sim.ok("down", says="Stopped")
    sim.no("down", says="is not running")
    sim.up("--snapshot", "here")
    sim.ok("ssh", f"test ! -e {after}", what="up --snapshot goes on from it")
    sim.ok("ssh", f"echo x > {after}; sync")
    sim.ok("down", says="Stopped")

    if unit != "evo":  # the same code; NBT EVO takes a minute to boot
        sim.up("--keep")
        sim.ok("ssh", f"test -e {after}", what="up --keep has the disk of the run before")
        if release_of(unit):
            sim.ok("open", says="NBT Manager is open", what="and its NBT Manager opens")
        sim.ok("down", says="Stopped")
    sim.up("--release", "none")
    sim.ok("ssh", f"test ! -e {after} -a ! -e {LAUNCHER}", what="a plain start is a clean unit")


def restarts(sim: Cli) -> None:
    """The unit restarts itself, as NBT Manager's Tools and the installer ask for: all of it comes back."""
    begun = time.monotonic()

    def ask() -> None:
        with contextlib.suppress(subprocess.TimeoutExpired):  # the restart takes the connection with it
            sim.run("ssh", "systemctl reboot" if sim.unit == "entrynav2" else "OnOffDSICommander appreset", timeout=30.0)

    threading.Thread(target=ask).start()
    states: list[bool] = []

    def back() -> bool:
        rc, said, _ = sim.run("status")
        states.append(rc == 0 and json.loads(said)["ready"])
        return states[-1] and False in states

    check(wait_until(back, 180.0, 0.5), f"restarted from inside, the unit is ready again ({time.monotonic() - begun:.0f} s)")
    sim.ok("open", says="NBT Manager is open", what="open, after a restart from inside")


def from_phone(sim: Cli) -> None:
    """A phone opens the closed manager through its door, while the car stands still."""
    sup = SimSupervisor.attached(get_target(sim.unit), PROFILE, paths.image_root(sim.unit),
                                 load_state(sim.unit, PROFILE, paths.image_root(sim.unit)))
    sim.run("ctl", "menu")
    check(wait_until(lambda: not drive.gui_live(sup), 30.0, 0.5), "MENU: the manager is closed")
    if sim.unit == "evo":
        check(wait_until(lambda: "group for phones up" in sim.run("log", "manager")[1], 60.0, 2.0),
              "the unit's own Wi-Fi for phones is up")
    phone = SimPhone(sup, door=True)
    said = []

    def answers(*wanted: str) -> bool:
        try:
            said.append(phone.wake())
        except (OSError, RuntimeError, http.client.HTTPException) as exc:
            said.append(str(exc))
        return said[-1] in wanted

    try:
        phone.trust()
        if sim.unit != "entrynav2":
            sim.ok("ctl", "set", "05", "00", "621", "19", "00", what="the car drives")
            check(wait_until(lambda: answers("moving"), 40.0, 1.0), f"no phone opens the manager then: {said[-1]}")
            sim.ok("ctl", "set", "05", "00", "621", "00", "00", what="the car stands still")
            time.sleep(2.0)
        version = json.loads(sim.run("status")[1])["manager"]
        if sim.unit == "nbt" and re.fullmatch(r"0\.([0-4]?\d|5[0-4])\.\d+", version):
            # Its iDrive does not tell which screen it shows, and these managers want to know.
            check(wait_until(lambda: answers("busy"), 10.0, 1.0), f"NBT Manager {version} on NBT: {said[-1]}, a known problem")
            return
        check(wait_until(lambda: answers("open"), 60.0, 1.0), f"a phone opens the manager: {said[-1]}")
        check(wait_until(lambda: drive.gui_live(sup), 20.0, 0.5), "and it is there")
    finally:
        phone.close()


def manager(sim: Cli, folder: str) -> None:
    unit = sim.unit
    sim.ok("install", release_of(unit), says=": installed")
    before = picture(sim, folder, "before")
    sim.ok("open", says="NBT Manager is open")
    if paths.unit_has_idrive(unit):
        check(picture(sim, folder, "manager") != before, "and is in the picture")
    sim.ok("open", says="NBT Manager is open", what="open, when it is already")
    sim.ok("log", "manager", "-n", "5")
    sim.no("open", "chess", says="chess is not installed")
    sim.no("log", "chess", says="no log of chess")
    other, app = sample("evo" if unit == "nbt" else "nbt"), sample(unit)
    if other:
        sim.no("install", other, says="not installed")

    if app:
        name = app_id(app)
        sim.ok("install", name, says=f"{name} ")
        sim.ok("apps", says=f"{name}\tstopped")
        menu = picture(sim, folder, "menu")
        sim.ok("open", name, says=f"{name} runs")
        sim.ok("apps", says=f"{name}\trunning")
        time.sleep(3.0)
        check(picture(sim, folder, "app") != menu, "its picture is there")
        sim.ok("open", name, says=f"{name} runs", what=f"open {name}, when it runs")
        check(sim.ok("log", name), "it has a log")
        sim.ok("leave", says="left")
        sim.ok("leave", says="no application runs", what="leave, when none runs")
        sim.ok("apps", says=f"{name}\tstopped")
    else:
        print("NOT CHECKED: an application; there is none for this unit here", flush=True)

    from_phone(sim)
    restarts(sim)
    sim.no("install", release_of(unit), says="rejected")  # not a newer one, as in a car
    sim.ok("open", says="NBT Manager is open", what="open, after a release was refused")
    if app:
        sim.ok("apps", says=f"{app_id(app)}\t", what="the application is still there")


if __name__ == "__main__":
    sys.exit(side_by_side(__file__, verify, sys.argv[1:],
                          [unit for unit in ("evo", "nbt", "entrynav2") if paths.has_image(unit)], NbtLock))
