#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The EntryNav2, live: its own Linux up, its accounts and network, BMW's iDrive with its main
menu, the controller in it, sound through ALSA, a snapshot, a restart.

  python3 tests/verify_entrynav2.py

NBT_SIM_SAVE_SHOTS=<folder> keeps the pictures.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time

from simtest import changed, check, chosen_tile, read_bmp, ssh_ok, ssh_rc, wait_until

from nbtsim.qemu import SimSupervisor
from nbtsim.ssh_util import wait_for_ssh
from nbtsim.targets import get_target

TARGET = get_target("entrynav2")
Box = tuple[int, int, int, int]
CLOCK, LIST = (1180, 10, 1275, 45), (160, 60, 780, 470)
TILES = (90, 55, 435, 120), (470, 55, 810, 120), (850, 55, 1190, 120)  # the main menu's three names


class Screen:
    def __init__(self, sup: SimSupervisor, folder: str) -> None:
        self.sup, self.folder = sup, folder
        self.rows: list[bytes] = []

    def take(self, name: str) -> "Screen":
        path = os.path.join(self.folder, f"entrynav2_{name}.bmp")
        self.sup.gpu.screenshot(path)
        width, height, self.rows = read_bmp(path)
        assert (width, height) == TARGET.panel, (width, height)
        return self

    def _pixels(self, box: Box):
        x0, y0, x1, y1 = box
        for row in self.rows[y0:y1]:
            for x in range(x0, x1):
                yield row[3 * x], row[3 * x + 1], row[3 * x + 2]

    def white(self, box: Box) -> int:
        """Light grey points: text."""
        return sum(1 for r, g, b in self._pixels(box) if min(r, g, b) > 130 and max(r, g, b) - min(r, g, b) < 40)

    def cursor(self) -> tuple[int, int]:
        """The middle of the orange cursor, or (-1, -1)."""
        found = [(x, y) for y, row in enumerate(self.rows) for x in range(0, TARGET.panel[0], 4)
                 if row[3 * x] > 140 and row[3 * x + 1] < 90 and row[3 * x + 2] < 60]
        if len(found) < 300:
            return -1, -1
        return sorted(x for x, _ in found)[len(found) // 2], sorted(y for _, y in found)[len(found) // 2]


def ctl(sup: SimSupervisor, *commands: str) -> None:
    for command in commands:
        ssh_ok(sup, f"{TARGET.controller} ctl {command}")
        time.sleep(0.5)


def main_menu(screen: Screen) -> bool:
    screen.take("menu")
    return screen.white(CLOCK) > 60 and all(screen.white(tile) > 700 for tile in TILES)


def settled(screen: Screen, name: str, quiet: float) -> list[bytes]:
    """The picture once iDrive has not drawn another for `quiet` seconds."""
    last, since = screen.take(name).rows, time.monotonic()
    deadline = since + 60.0
    while time.monotonic() - since < quiet:
        if time.monotonic() > deadline:
            check(False, f"iDrive's picture comes to rest ({name})")
        time.sleep(0.5)
        now = screen.take(name).rows
        if changed(last, now):
            last, since = now, time.monotonic()
    return last


def ssh_up(sup: SimSupervisor) -> None:
    wait_for_ssh(TARGET.default_ssh_host, sup.ssh_port, TARGET.default_ssh_user, TARGET.default_ssh_password, timeout=30.0)


def gates(sup: SimSupervisor, screen: Screen) -> None:
    print("=== Gate 1: the unit's system ===", flush=True)
    begun = time.monotonic()
    sup.start()
    sup.wait_for_boot(timeout=60.0)
    ssh_up(sup)
    check(True, f"up with SSH in {time.monotonic() - begun:.0f} s")
    kernel = ssh_ok(sup, "uname -r; uname -m; cat /proc/1/comm").split()
    check(kernel[0].startswith("3.12.25") and kernel[1:] == ["armv7l", "systemd"], f"the unit's Linux and systemd: {kernel}")
    check(wait_until(lambda: TARGET.internal_ip in ssh_ok(sup, "ip addr show"), 15.0), f"{TARGET.internal_ip} on the car's network")
    check(ssh_rc(sup, "touch /usr/x")[0] != 0 and ssh_rc(sup, "touch /var/local/x && rm /var/local/x")[0] == 0,
          "the system is read-only, /var/local is not")

    print("\n=== Gate 2: iDrive's main menu ===", flush=True)
    check(wait_until(lambda: main_menu(screen), 60.0, 1.0), "BMW's iDrive draws its main menu, with names and the time")
    pid = ssh_ok(sup, "pidof HmiMain3D").strip()

    print("\n=== Gate 3: the controller ===", flush=True)
    time.sleep(3.0)
    ctl(sup, "key menu")
    time.sleep(3.0)
    tile = chosen_tile(screen.take("overview").rows, (22, 186, 198, 350))
    check(tile[0] > 0.5 and tile[1] < 0.05,
          f"MENU shows all tiles, the chosen one lit in orange ({tile[0]:.0%}) over its reflection ({tile[1]:.0%} black)")
    ctl(sup, "push")
    check(wait_until(lambda: main_menu(screen), 15.0, 1.0), "a press goes back to the main menu")
    wait_until(lambda: screen.take("first").cursor()[0] > 0, 10.0, 1.0)
    first = screen.cursor()
    ctl(sup, "turn 1")
    wait_until(lambda: screen.take("turned").cursor()[0] > first[0] + 200, 10.0, 1.0)
    second = screen.cursor()
    check(0 < first[0] < second[0] - 200, f"a turn moves the cursor to the next tile: {first} -> {second}")
    ctl(sup, "turn 1")
    time.sleep(2.0)
    before = sup.gpu.status()["frame_seq"]
    ctl(sup, "turn 1")  # to the first tile beyond the edge: the menu slides
    time.sleep(1.0)
    drawn = sup.gpu.status()["frame_seq"] - before
    check(drawn >= 8, f"the menu slides smoothly: {drawn} frames")
    ctl(sup, "turn -1", "push")
    check(wait_until(lambda: screen.take("vehicle").white(LIST) > 1500 and not main_menu(screen), 15.0, 1.0),
          "a press opens My Vehicle, a list with its texts")
    check(wait_until(lambda: screen.take("vehicle").cursor()[1] > 0, 10.0, 1.0), "its cursor is on a row")
    at = screen.cursor()
    ctl(sup, "turn 1")
    wait_until(lambda: screen.take("vehicle_turned").cursor()[1] > at[1] + 20, 10.0, 1.0)
    now = screen.cursor()
    check(now[1] > at[1] + 20, f"a turn goes down the list: {at} -> {now}")
    ctl(sup, "key menu")
    check(wait_until(lambda: main_menu(screen), 15.0, 1.0), "MENU goes back to the main menu")

    print("\n=== Gate 4: sound ===", flush=True)
    for name in ("entertainment", "navi", "tel_out1"):
        before = sup.gpu.audio()
        out = ssh_ok(sup, f"/nbt-sim/bin/audio-smoke {name} 1000").strip()
        time.sleep(0.3)
        after = sup.gpu.audio()
        loud = after["loud_frames"] - before["loud_frames"]
        check(40000 < loud < 50000, f"{out}, {loud} of them heard on the PC")

    print("\n=== Gate 5: a snapshot ===", flush=True)
    menu = settled(screen, "before", 7.0)  # its last frame, the tile at the edge gone, comes seconds after the others

    def vehicle(name: str) -> list[bytes]:
        """My Vehicle, two rows down: texts iDrive has not drawn on the main menu."""
        ctl(sup, "turn 2", "push")
        settled(screen, name, 2.0)
        ctl(sup, "turn 2")
        return settled(screen, name, 2.0)

    ms = sup.snapshots().save("gate")
    ssh_ok(sup, "touch /tmp/after")
    first = vehicle("snapshot_1")
    check(changed(menu, first) > 10000, f"saved in {ms:.0f} ms, iDrive goes on")
    ms = sup.snapshots().load("gate")
    time.sleep(1.0)
    check(ssh_rc(sup, "test -e /tmp/after")[0] != 0 and ssh_ok(sup, "pidof HmiMain3D").strip() == pid,
          f"loaded in {ms:.0f} ms, the unit is as it was; iDrive never ended")
    points = changed(menu, screen.take("loaded").rows), changed(first, vehicle("snapshot_2"))
    check(points == (0, 0), f"its picture is the same, and a list opened from it: {points} points differ")
    sup.stop()
    sup.fresh_overlay, sup.snapshot = False, "gate"
    begun = time.monotonic()
    sup.start()
    ssh_up(sup)
    took = time.monotonic() - begun
    points = changed(menu, screen.take("session").rows), changed(first, vehicle("snapshot_3"))
    check(points == (0, 0), f"a new session goes on from it in {took:.1f} s, with the same pictures: {points} points differ")
    ctl(sup, "key menu")
    time.sleep(2.0)

    print("\n=== Gate 6: a program of its own window, then a restart ===", flush=True)
    rc, out, err = ssh_rc(sup, "XDG_RUNTIME_DIR=/run/system/0 /nbt-sim/bin/gl-smoke 12", timeout=60.0)
    frames = re.search(r"(\d+) frames in", out)
    check(rc == 0 and frames is not None and int(frames.group(1)) > 400,
          f"gl-smoke, which does not read what the compositor sends it, draws on: {(out + err).splitlines()[-1:]}")
    boots = sup.boot_count()
    try:
        ssh_rc(sup, "reboot -f", timeout=5.0)
    except subprocess.TimeoutExpired:
        pass  # it takes the connection with it
    sup.wait_for_boot(min_count=boots + 1, timeout=60.0)
    ssh_up(sup)
    screen.take("restarting")
    check(wait_until(lambda: main_menu(screen), 60.0, 1.0), "after a restart the main menu is back")


def main() -> int:
    kept = os.environ.get("NBT_SIM_SAVE_SHOTS")
    with tempfile.TemporaryDirectory(prefix="nbt-sim-shots-") as temporary:
        folder = kept or temporary
        os.makedirs(folder, exist_ok=True)
        sup = SimSupervisor(TARGET, profile="verify", ssh_port=TARGET.default_ssh_port + 20, fresh_overlay=True)
        begun = time.monotonic()
        try:
            gates(sup, Screen(sup, folder))
        except (AssertionError, RuntimeError, TimeoutError, OSError) as exc:
            print(exc, flush=True)
            return 1
        finally:
            sup.stop()
    print(f"\nThe EntryNav2 passed in {time.monotonic() - begun:.0f} s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
