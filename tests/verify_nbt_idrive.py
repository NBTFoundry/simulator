#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""NBT's own iDrive (HmiMain3D, x86) in the simulator, and an NBT Manager release in it: started,
its menus and the controller, the car's values it takes, the manager opened from Multimedia, an
application installed, opened and left, the manager opened a dozen times, both on a display that
cannot be locked, the menu on a unit that keeps a hidden video window behind iDrive, a snapshot.
About three minutes.

Needs the image with iDrive (./setup.sh --qnx DIR --psdzdata DIR):

  python3 tests/verify_nbt_idrive.py

The release and the application: NBT_SIM_X86_RELEASE and NBT_SIM_X86_APP, as for verify_nbt.py.
Pictures and logs in NBT_SIM_SAVE_SHOTS=<folder>, else a temporary folder.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import time

from simtest import LAUNCHER, bootstrap_manager, changed, check, read_bmp, release_info, ssh_ok, ssh_rc, wait_until
from verify_nbt import x86_app, x86_release

from nbtsim import drive, interrupt, known  # noqa: E402
from nbtsim.paths import image_root  # noqa: E402
from nbtsim.phone import SimPhone, ctl, install_package  # noqa: E402
from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.ssh_util import wait_for_ssh  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402

# The main menu's entries and the screens they open.
MENU = {"Multimedia": 617, "Radio": 571, "Telephone": 513, "BMW Services": 725, "Vehicle information": 1125, "Settings": 1145}
TRACE, LOG = "/tmp/hmi-trace.log", "/tmp/hmi.log"


class Unit:
    def __init__(self, sup: SimSupervisor, shots: str) -> None:
        self.sup, self.shots = sup, shots

    def shot(self, name: str) -> list[bytes]:
        path = os.path.join(self.shots, f"{name}.bmp")
        assert self.sup.gpu is not None
        self.sup.gpu.screenshot(path)
        return read_bmp(path)[2]

    def still(self, name: str) -> list[bytes]:
        """The picture once iDrive has stopped moving it."""
        last, end = self.shot(name), time.monotonic() + 10.0
        while time.monotonic() < end:
            time.sleep(0.7)
            now = self.shot(name)
            if changed(last, now) < 50:
                return now
            last = now
        return last

    def read(self, path: str) -> str:
        return ssh_rc(self.sup, f"cat {path} 2>/dev/null", timeout=60.0)[1]

    def goes_to(self, state: int, timeout: float = 15.0) -> bool:
        return wait_until(lambda: drive.state(self.sup) == state, timeout, 0.3)

    def start(self) -> float:
        begun = time.monotonic()
        ssh_rc(self.sup, "rm -f /tmp/hmi-context")
        drive.start_screen(self.sup, True, drive.has_manager(self.sup))
        there = wait_until(lambda: drive.state(self.sup) == drive.MAIN_MENU["nbt"] or "rc=" in self.read(LOG), 120.0, 1.0)
        check(there and "rc=" not in self.read(LOG), f"iDrive is in its main menu after {time.monotonic() - begun:.0f} s")
        return time.monotonic() - begun

    def alive(self, when: str) -> None:
        check("rc=" not in self.read(LOG) and "FAULT" not in self.read(TRACE), f"iDrive runs {when}, no crash")


def starts(unit: Unit) -> None:
    print("\n=== Gate 1: iDrive starts ===", flush=True)
    unit.start()
    log, trace = unit.read(LOG), unit.read(TRACE)
    check("ldd:FATAL" not in log and "unresolved" not in log.lower(), f"every library and symbol resolved")
    shaders = [line for line in unit.read("/tmp/sim-shaders.log").splitlines() if line.startswith("shader ")]
    unknown = [line for line in shaders if not line.endswith(("from a scene", ".glsl"))]
    check(len(shaders) >= 40 and not unknown and "glShaderBinary failed" not in trace,
          f"each of its binary shaders has its source among its own files: {len(shaders)}, unknown {unknown[:2]}")
    status = ssh_ok(unit.sup, "sim-most ctl status")
    check(re.search(r'client \d+ "HMI_HU"', status) is not None, "it is a client of the MOST service")
    sizes = [line for line in ssh_ok(unit.sup, "sim-wal sim list").splitlines() if "WAL 0x100 " in line]
    check(bool(sizes) and "visible=1" in sizes[0] and "bound=1" in sizes[0], f"its window is WalServer's 0x100, shown: {sizes}")


def menus(unit: Unit) -> None:
    print("\n=== Gate 2: the menus, with the controller ===", flush=True)
    sup = unit.sup
    drive.main_menu(sup)
    home = unit.still("menu")
    seen = [home]
    for place, (name, state) in enumerate(MENU.items()):
        drive.main_menu(sup)
        if place:
            ctl(sup, f"turn {place}")
            time.sleep(1.0)
        ctl(sup, "push")
        opened = unit.goes_to(state)
        picture = unit.still(name.replace(" ", "_").lower())
        check(opened and all(changed(other, picture) > 5000 for other in seen),
              f"{name} opens (state {drive.state(sup)}) with a picture of its own")
        seen.append(picture)
        ctl(sup, "key back" if place % 2 else "key menu")
        check(unit.goes_to(drive.MAIN_MENU["nbt"]), f"{'BACK' if place % 2 else 'MENU'} leaves it")
    drive.main_menu(sup)
    points = changed(home, unit.still("menu_again"))
    check(points < 3000, f"the main menu is as it was ({points} points differ: the clock)")
    before = drive.context(sup)
    for step in (2, -1, -1):
        ctl(sup, f"turn {step}")
        time.sleep(0.7)
    check(drive.context(sup) == before, f"two steps down and two up end where they began: {before}")
    most = unit.read("/dev/shmem/sim-most.log")
    for function, what in (("515", "the time"), ("509", "the trip computer's averages")):
        check(re.search(rf"E0\.00 fn {function} op C .* -> 1 client\(s\)", most) is not None, f"it asked the car for {what}")
    unit.alive("on")


def the_manager(unit: Unit, release: str, app: str) -> None:
    print(f"\n=== Gate 3: NBT Manager in iDrive ({os.path.basename(release)}) ===", flush=True)
    sup = unit.sup
    drive.stop_screen(sup)
    rc, out, err = bootstrap_manager(sup, release, release, timeout=300.0)
    check(rc == 0 and "INSTALLED" in out, f"the launcher installs it as the installer does: {(out + err).strip()[:120]}")
    refresh = ssh_rc(sup, f"{LAUNCHER} --refresh-setup", timeout=300.0)
    check(refresh[0] == 0 and "REFRESHED" in refresh[1], f"--refresh-setup: {refresh[1].strip()[:120]}")
    unit.start()
    integrated = r"Integration of application \d+ \(NbtManager\) took"
    check(wait_until(lambda: re.search(integrated, unit.read(TRACE)) is not None, 30.0, 1.0), "iDrive loads its plugin and integrates it")
    ctl(sup, "reverse on")  # this iDrive is the second one since the unit was switched on
    parking = unit.goes_to(interrupt.PARKING["nbt"])
    ctl(sup, "reverse off")
    check(parking and unit.goes_to(drive.MAIN_MENU["nbt"]), "reverse gear brings its parking screen, and takes it off")
    begun = time.monotonic()
    drive.open_manager(sup)
    entry = drive.context(sup)
    manager = unit.still("manager")
    check(drive.gui_live(sup) and entry is not None, f"it opens from Multimedia with the knob ({time.monotonic() - begun:.0f} s)")
    ctl(sup, "turn 1")
    time.sleep(1.5)
    check(changed(manager, unit.shot("manager_turned")) > 500, "the knob moves in the manager")
    check(drive.context(sup) == entry, f"and not in iDrive behind it: {entry}")
    ctl(sup, "key menu")
    check(wait_until(lambda: not drive.gui_live(sup), 15.0) and unit.goes_to(drive.MAIN_MENU["nbt"]), "MENU goes to iDrive's main menu")
    unit.alive("with the manager in it")
    if not app:
        print("NOT CHECKED: an application; there is none here", flush=True)
        return

    print(f"\n=== Gate 4: an application ({os.path.basename(app)}) ===", flush=True)
    drive.open_manager(sup)
    phone = SimPhone(sup)
    phone.trust()
    result = install_package(phone, app, shown=lambda: drive.shown_screen(sup) == "review")
    check(result[1:2] == ["installed"], f"installed from the phone: {result}")
    name = next(iter(phone.apps()))
    list_picture = unit.still("applications")
    drive.open_app(sup, name)
    time.sleep(3.0)
    check(drive.running(sup, name) and changed(list_picture, unit.shot(name)) > 50000, f"{name} runs, its picture is there")
    held = drive.leave_app(sup, lambda: not drive.running(sup, name))
    check(wait_until(lambda: not drive.running(sup, name), 10.0), f"BACK held {held:.1f} s leaves it")
    drive.main_menu(sup)
    check(not drive.gui_live(sup), "and iDrive's main menu is a MENU away")
    unit.alive("after it")


def focus_lasts(unit: Unit, version: str) -> None:
    """NBT's iDrive refuses a focus event used more than ten times (its own code, so in a car too)."""
    print("\n=== Gate 5: the manager opened a dozen times ===", flush=True)
    sup = unit.sup
    refusal = "FocusEvent counter > 10"
    drive.open_manager(sup)
    opened = 1
    for _ in range(11):  # BACK leaves iDrive on the manager's entry
        ctl(sup, "key back")
        if not wait_until(lambda: not drive.gui_live(sup), 15.0, 0.3):
            break
        time.sleep(1.5)
        ctl(sup, "push")
        if not wait_until(lambda: drive.gui_live(sup), 15.0, 0.3):
            break
        time.sleep(1.5)
        opened += 1
    refused = unit.read(TRACE).count(refusal)
    said = f"opened {opened} times of 12, iDrive refused it its focus {refused} times"
    if (opened < 12 or refused) and known.of_manager(known.FOCUS, version, "nbt"):
        print(f"KNOWN PROBLEM of NBT Manager {version} ({known.FOCUS}): {said}", flush=True)
    else:
        check(opened == 12 and not refused, said)
    ctl(sup, "key menu")
    wait_until(lambda: not drive.gui_live(sup), 15.0)
    unit.alive("after them")


def no_lock(unit: Unit, version: str, app: str) -> None:
    """An NBT whose window with GLES 2 cannot be locked (software L15184A, manager #21): the menu and an
    application, upright and in the right colours, as where the display can be locked."""
    print("\n=== Gate 6: a display that cannot be locked ===", flush=True)
    sup = unit.sup
    drive.open_manager(sup)
    locked = unit.still("locked_manager")
    drive.main_menu(sup)
    check(wait_until(lambda: not drive.gui_live(sup), 15.0), "the manager closed, its display with it")
    ssh_ok(sup, "echo configs=565l,8880g > /dev/shmem/sim-kd.conf")
    try:
        drive.open_manager(sup)
        menu = unit.still("nolock_manager")
        points = changed(locked, menu)
        check(drive.gui_live(sup) and points < 3000, f"the manager opens with the same picture ({points} points differ)")
        check(re.search(r"car screen: WAL id 0x1290 \(GLES config 2, 32-bit", unit.read(drive.DEBUG_LOG)) is not None,
              "drawn with GLES, as its log says")
        if not app:
            print("NOT CHECKED: an application; there is none here", flush=True)
            return
        phone = SimPhone(sup)
        phone.trust()
        name = next(iter(phone.apps()))
        try:
            drive.open_app(sup, name)
        except RuntimeError as exc:
            if not known.of_manager(known.NO_LOCK, version, "nbt"):
                raise
            print(f"KNOWN PROBLEM of NBT Manager {version} ({known.NO_LOCK}): {str(exc).splitlines()[0]}", flush=True)
            drive.main_menu(sup)
            return
        time.sleep(3.0)
        picture = unit.shot(f"nolock_{name}")
        drawn = drive.running(sup, name) and changed(menu, picture) > 50000
        said = [line for line in phone.app_log(name).splitlines() if "display:" in line]
        check(drawn and any("GLES config 2" in line for line in said), f"{name} runs, its picture is there: {said[-1:]}")
        drive.leave_app(sup, lambda: not drive.running(sup, name))
        check(wait_until(lambda: not drive.running(sup, name), 10.0), "and it is left as ever")
        drive.main_menu(sup)
        unit.alive("after it")
    finally:
        ssh_ok(sup, "rm -f /dev/shmem/sim-kd.conf")


# What NBTs were seen to keep hidden behind iDrive (256): M15392A its early video's window (installer #4),
# L15184A the cameras' and videos' after a USB video (manager #21).
BEHIND = {"0x400": ("window 0x400 300 0", "destroy 0x41c", "destroy 0x41d"),
          "0x41c": ("window 0x41c 1052 0", "window 0x41d 1053 0", "destroy 0x400")}


def video_behind(unit: Unit, version: str, video: str) -> None:
    """The menu has its place in front of iDrive although `video` is hidden behind it, and leaves it to a
    camera shown in that window."""
    print(f"\n=== Gate 7: the hidden video window {video} behind iDrive ===", flush=True)
    sup = unit.sup
    level = BEHIND[video][0].split()[2]

    def ours() -> str:
        found = [line for line in ssh_ok(sup, "sim-wal sim list").splitlines() if "WAL 0x1290 " in line]
        return found[0] if found else ""

    def windows(*those: str) -> None:
        for one in those:
            ssh_ok(sup, f"sim-wal sim {one}")

    windows("window 0x100 256 1", *BEHIND[video])
    try:
        try:
            drive.open_manager(sup)
            shown = wait_until(lambda: "z=255 visible=1" in ours(), 15.0)
        except RuntimeError:
            shown = False
        if not shown and known.of_manager(known.BEHIND, version, "nbt"):
            print(f"KNOWN PROBLEM of NBT Manager {version} ({known.BEHIND}): {ours()}", flush=True)
            return
        check(shown, f"the manager's window just in front of iDrive: {ours()}")
        menu = unit.still(f"behind_{video}")
        ssh_ok(sup, f"sim-wal sim window {video} {level} 1")
        check(wait_until(lambda: "visible=0" in ours(), 5.0), "a camera in that window: the manager makes way")
        ssh_ok(sup, f"sim-wal sim window {video} {level} 0")
        check(wait_until(lambda: "z=255 visible=1" in ours(), 20.0), "the camera gone: the manager is back")
        points = changed(menu, unit.still(f"behind_{video}_again"))
        check(points < 3000, f"with the same picture ({points} points differ)")
    finally:
        windows("window 0x100 5 1", "window 0x400 1 0", "window 0x41d 2 0", "window 0x41c 3 0")
        drive.main_menu(sup)
        wait_until(lambda: not drive.gui_live(sup), 15.0)
    unit.alive("after it")


def snapshot(unit: Unit) -> None:
    print("\n=== Gate 8: a snapshot with iDrive ===", flush=True)
    sup = unit.sup

    def page(name: str) -> list[bytes]:
        drive.main_menu(sup)
        ctl(sup, f"turn {len(MENU) - 1}")
        time.sleep(1.0)
        ctl(sup, "push")
        unit.goes_to(MENU["Settings"])
        return unit.still(name)

    drive.main_menu(sup)
    home = unit.still("snapshot")
    save = sup.snapshots().save("idrive")
    settings = page("snapshot_page")
    load = sup.snapshots().load("idrive")
    time.sleep(1.0)
    points = changed(home, unit.still("snapshot_loaded")), changed(settings, page("snapshot_page_again"))
    check(changed(home, settings) > 5000 and max(points) < 3000,
          f"saved in {save:.0f} ms, loaded in {load:.0f} ms: the same pictures ({points} points differ)")
    unit.alive("on from it")


def main() -> int:
    target, release, app = get_target("nbt"), x86_release(), x86_app()
    shots = os.environ.get("NBT_SIM_SAVE_SHOTS") or tempfile.mkdtemp(prefix="nbt-sim-nbt-idrive-")
    os.makedirs(shots, exist_ok=True)
    sup = SimSupervisor(target, profile="verify-nbt-idrive", cache_root=os.environ.get("NBT_SIM_CACHE") or image_root("nbt"),
                        ssh_port=target.default_ssh_port + 22, autostart_ssh=True, fresh_overlay=True, enable_gpu=True,
                        headless_gpu=True)
    unit = Unit(sup, shots)
    sup.start()
    try:
        check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user, target.default_ssh_password,
                           timeout=60.0), "SSH up")
        if not drive.has_idrive(sup):
            print("SKIPPED: this image has no iDrive (see this file's header)", flush=True)
            return 0
        starts(unit)
        menus(unit)
        the_manager(unit, release, app)
        version = release_info(release)[1].get("version", "?")
        focus_lasts(unit, version)
        no_lock(unit, version, app)
        for video in BEHIND:
            video_behind(unit, version, video)
        snapshot(unit)
        print(f"\nALL NBT IDRIVE GATES PASSED (NBT Manager {release_info(release)[1].get('version', '?')})", flush=True)
        return 0
    except Exception:
        for name, path in (("hmi_trace", TRACE), ("manager_debug", drive.DEBUG_LOG), ("hmi", LOG)):
            try:
                with open(os.path.join(shots, f"{name}.log"), "w", encoding="utf-8") as fh:
                    fh.write(unit.read(path))
            except Exception as exc:
                print(f"(no {name}: {exc})", flush=True)
        try:
            unit.shot("failed")
        except Exception as exc:
            print(f"(no picture: {exc})", flush=True)
        print(f"the logs and the panel are in {shots}", flush=True)
        raise
    finally:
        sup.stop()


if __name__ == "__main__":
    sys.exit(main())
