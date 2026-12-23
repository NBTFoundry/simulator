#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""NBT Manager on the EntryNav2, live: installed as the installer does, loaded by BMW's iDrive,
opened from its Media/Radio menu with the controller, reached by a paired phone over the unit's
Wi-Fi, left with MENU, and there again after a restart.

  python3 tests/verify_entrynav2_manager.py

The release: NBT_SIM_ENTRYNAV2_RELEASE, else the newest nbt-manager-<version>-entrynav2.nbtr in
~/.cache/nbt-sim/releases (NBT_SIM_MANAGER_KEY: the public key it is signed for);
tools/manager_gate.py --target entrynav2 builds one. NBT_SIM_EVO_RELEASE: NBT EVO's, which this
unit has to refuse. The manager says in its log when it has no window on this unit yet, or does
not read its controller: its picture, or its cursor, is then not checked. NBT_SIM_SAVE_SHOTS=<folder> keeps the pictures.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time

from simtest import LAUNCHER, bootstrap_manager, changed, check, newest_release, release_info, ssh_ok, ssh_rc, wait_until
from verify_entrynav2 import LIST, TARGET, Screen, ctl, main_menu, ssh_up

from nbtsim.manager import install_manager
from nbtsim.phone import SimPhone
from nbtsim.qemu import SimSupervisor

DEBUG_LOG = "/var/opt/nbt-manager/manager/debug.log"
PLUGIN = f"{TARGET.hmi_root}/Plugins/NbtManager"
NO_WINDOW, NO_CONTROLLER = "no window", "controller input unavailable"
MANAGER_SURFACE = 1290  # iDrive's is 0 on this unit
TITLE = (60, 10, 560, 70)


def layer_manager(sup: SimSupervisor, what: str) -> str:
    """LayerManagerControl's answer, asked in iDrive's Wayland session."""
    return ssh_rc(sup, "export $(tr \"\\0\" \"\\n\" < /proc/$(pidof HmiMain3D)/environ | grep ^XDG_RUNTIME_DIR=); "
                       f"LayerManagerControl get {what}")[1]


def on_screen(sup: SimSupervisor) -> list[int]:
    """The surfaces on iDrive's layer, the first on top."""
    order = re.search(r"render order:(.*)", layer_manager(sup, "layer 0x80000000"), re.I)
    return [int(n) for n in re.findall(r"(\d+)\(0x", order.group(1))] if order else []


def gates(sup: SimSupervisor, screen: Screen, release: str) -> str:
    """What was left out, for the summary."""
    def log() -> str:
        return ssh_rc(sup, f"cat {DEBUG_LOG}")[1]

    def said(text: str, timeout: float = 30.0) -> bool:
        return wait_until(lambda: text in log(), timeout, 1.0)

    def idrive() -> str:
        return ssh_rc(sup, "pidof HmiMain3D")[1].strip()

    def media(name: str) -> None:
        """Media/Radio, the main menu's first tile. A press while the menu still moves is lost."""
        def listed() -> bool:
            return screen.take(name).white(LIST) > 1000 and not main_menu(screen) and screen.take(name).cursor()[1] > 0

        for _ in range(3):
            time.sleep(2.0)
            ctl(sup, "push")
            if wait_until(listed, 6.0, 1.0):
                break
        check(listed(), "a press on the first tile opens Media/Radio")

    def open_entry() -> bool:
        """App Manager: the third row, or a later one when the unit has more sources."""
        ctl(sup, "turn 1")
        for _ in range(4):
            ctl(sup, "turn 1")
            time.sleep(1.0)
            screen.take("entry")
            ctl(sup, "push")
            if said("entry selected", 6.0):
                return True
            ctl(sup, "key back")
            time.sleep(2.0)
        return False

    print(f"=== Gate 1: installed ({os.path.basename(release)}) ===", flush=True)
    sup.start()
    sup.wait_for_boot(timeout=60.0)
    ssh_up(sup)
    other = os.environ.get("NBT_SIM_EVO_RELEASE")
    if other:
        rc, out, err = bootstrap_manager(sup, release, other)
        check(rc != 0 and "INSTALLED" not in out, f"NBT EVO's release is refused: {(out + err).strip()[:100]}")
    version = install_manager(sup, release)
    files = ssh_ok(sup, f"ls {PLUGIN}; test -x {LAUNCHER}")
    check("libNbtManager.so" in files, f"NBT Manager {version}, its plugin in iDrive's folder")
    check(ssh_rc(sup, f"touch {PLUGIN}/x")[0] != 0, "the system is read-only again")

    # The manager writes this log only when the file is there.
    ssh_ok(sup, f"umask 077; : > {DEBUG_LOG}")

    print("\n=== Gate 2: loaded by iDrive after a restart ===", flush=True)
    restart(sup)
    ssh_up(sup)
    check(wait_until(lambda: main_menu(screen), 60.0, 1.0), "iDrive draws its main menu")
    check(said("plugin["), "iDrive has loaded the plugin")
    check(wait_until(lambda: "-i wlan0 -p tcp -m tcp --dport 8081 -j ACCEPT" in ssh_ok(sup, "iptables -S"), 15.0, 1.0),
          "the door listens to phones: port 8081 open on wlan0")
    # A press in the moment the plugin's own start of the background services holds the manager's lock is lost.
    check(said("--autostart"), "the plugin starts the background services")
    time.sleep(2.0)
    pid = idrive()

    print("\n=== Gate 3: opened from Media/Radio ===", flush=True)
    media("media")
    check(open_entry(), "the knob reaches App Manager, a press opens it")
    check(said("GUI ready") and said("hold phase 2: show"), "the plugin holds iDrive's screen for the manager, its GUI is up")
    time.sleep(2.0)
    left_out = ""
    if NO_WINDOW in log():
        left_out = "; not checked: its picture, this manager has no window on the EntryNav2 yet"
        print("NOT CHECKED: its picture; this manager has no window on the EntryNav2 yet", flush=True)
    else:
        # iDrive's own page for the time it is held changes the picture too: LayerManager says whose it is.
        check(wait_until(lambda: MANAGER_SURFACE in on_screen(sup), 10.0, 1.0),
              f"LayerManager shows the manager's surface {MANAGER_SURFACE}: {on_screen(sup)} on iDrive's layer")
        owner = re.search(r"created by pid:\s*(\d+)", layer_manager(sup, f"surface {MANAGER_SURFACE}"))
        program = ssh_rc(sup, f"readlink /proc/{owner.group(1)}/exe")[1].strip() if owner else ""
        check("nbt-manager" in program, f"its window is the manager's: {program!r}")
        still = screen.take("manager").rows
        check(screen.white(TITLE) > 300, "with its title")
        if NO_CONTROLLER in log():
            left_out = "; not checked: its cursor, this manager does not read the controller on the EntryNav2 yet"
            print("NOT CHECKED: its cursor; this manager does not read the controller on the EntryNav2 yet", flush=True)
        else:
            ctl(sup, "turn 1")
            check(wait_until(lambda: changed(still, screen.take("manager_turned").rows, 0) > 300, 5.0, 1.0),
                  "a turn moves its cursor")

    print("\n=== Gate 4: a phone on the unit's Wi-Fi ===", flush=True)
    check("firewall: TCP 8080 open on wlan0" in log(), "the manager opens port 8080 for its session")
    phone = SimPhone(sup)
    try:
        phone.trust()
        status, data = phone.request("GET", "/v1/apps")
        check(status == 200 and data.startswith(b"APPS"), f"a phone paired earlier is answered: {data.decode().strip()!r}")
        stranger = SimPhone(sup, "Stranger")
        try:
            check(stranger.request("GET", "/v1/apps")[0] == 403, "an unknown phone is not")
        finally:
            stranger.close()
    finally:
        phone.close()

    print("\n=== Gate 5: MENU leaves it ===", flush=True)
    ctl(sup, "key menu")
    check(said("manager closed") and wait_until(lambda: main_menu(screen), 15.0, 1.0),
          "iDrive's main menu is back, the manager has ended")
    check(MANAGER_SURFACE not in on_screen(sup), "its surface has left the screen")
    rules = ssh_ok(sup, "iptables -S")
    check("--dport 8080" not in rules and "--dport 8081" in rules, "its port is closed, the door's still open")
    check(idrive() == pid, "iDrive never ended")

    print("\n=== Gate 6: a second time, and after a restart ===", flush=True)
    ssh_ok(sup, f": > {DEBUG_LOG}")
    media("again")
    ctl(sup, "push")  # iDrive keeps the cursor on it
    check(said("GUI ready"), "App Manager opens again")
    ssh_ok(sup, f": > {DEBUG_LOG}")
    restart(sup)
    ssh_up(sup)
    check(wait_until(lambda: main_menu(screen), 60.0, 1.0) and said("plugin["), "after a restart iDrive loads it again")
    return left_out


def restart(sup: SimSupervisor) -> None:
    boots = sup.boot_count()
    try:
        ssh_rc(sup, "sync; reboot -f", timeout=5.0)
    except subprocess.TimeoutExpired:
        pass  # it takes the connection with it
    sup.wait_for_boot(min_count=boots + 1, timeout=60.0)


def main() -> int:
    release = os.environ.get("NBT_SIM_ENTRYNAV2_RELEASE") or newest_release("entrynav2")
    if not release:
        print("No EntryNav2 release: set NBT_SIM_ENTRYNAV2_RELEASE, or tools/manager_gate.py --target entrynav2")
        return 1
    kept = os.environ.get("NBT_SIM_SAVE_SHOTS")
    with tempfile.TemporaryDirectory(prefix="nbt-sim-shots-") as temporary:
        folder = kept or temporary
        os.makedirs(folder, exist_ok=True)
        sup = SimSupervisor(TARGET, profile="verify", ssh_port=TARGET.default_ssh_port + 20, fresh_overlay=True)
        begun = time.monotonic()
        try:
            left_out = gates(sup, Screen(sup, folder), release)
        except (AssertionError, RuntimeError, TimeoutError, OSError) as exc:
            print(exc, flush=True)
            for command in (f"tail -n 40 {DEBUG_LOG}", "iptables -S | grep nbt"):
                try:
                    print(f"--- {command}\n{ssh_rc(sup, command)[1]}", flush=True)
                except (RuntimeError, OSError, subprocess.TimeoutExpired):
                    break
            return 1
        finally:
            sup.stop()
    print(f"\nNBT Manager on the EntryNav2 passed in {time.monotonic() - begun:.0f} s{left_out}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
