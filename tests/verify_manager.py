#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The pre-release gate: an NBT Manager release in the unit's own iDrive.

Installs a release as the installer does, starts iDrive (HmiMain3D) with what the
release set up (plugin, shim), then opens the manager as a driver does: MENU's first
tile (Media/Radio), the knob down to "App Manager", a press. The manager shows over
iDrive, the knob and the press reach it through the shim and not iDrive, BACK closes
it and gives the list back to iDrive.

Needs the full image (see verify_phase2b.py):

  NBT_SIM_CACHE=~/.cache/nbt-sim-full python3 tests/verify_manager.py

  NBT_SIM_EVO_RELEASE  the release (default: the newest
                       ~/.cache/nbt-sim/releases/nbt-manager-<version>.nbtr; a build
                       from manager main: build/kit-release/manager.nbtr)

About eight minutes. Pictures and logs in NBT_SIM_SAVE_SHOTS=<folder>, else a
temporary folder.
"""
from __future__ import annotations

import glob
import os
import re
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from nbtsim.init_cmd import DEFAULT_CACHE_ROOT  # noqa: E402
from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.ssh_util import wait_for_ssh  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402
from simtest import LAUNCHER, bootstrap_manager, check, release_info, ssh_ok, ssh_rc  # noqa: E402

STATE = "/var/opt/nbt-manager/state/manager"
DEBUG_LOG = "/var/opt/nbt-manager/manager/debug.log"
CONTEXT = re.compile(r"StateID=(\d+), FocusIndex=(\d+), ListIndex=(\d+)")


def evo_release() -> str:
    path = os.environ.get("NBT_SIM_EVO_RELEASE")
    if path:
        return path

    def version(p: str) -> tuple[int, ...]:
        found = re.search(r"nbt-manager-([0-9.]+)\.nbtr$", p)
        return tuple(int(x) for x in found.group(1).split(".")) if found else ()

    found = [p for p in glob.glob(os.path.expanduser("~/.cache/nbt-sim/releases/nbt-manager-*.nbtr"))
             if not p.endswith("-x86.nbtr") and version(p)]
    if not found:
        raise SystemExit("No Evo release: set NBT_SIM_EVO_RELEASE or put one in ~/.cache/nbt-sim/releases")
    return max(found, key=version)


def main() -> int:
    target = get_target("evo")
    release = evo_release()
    shot_dir = os.environ.get("NBT_SIM_SAVE_SHOTS") or tempfile.mkdtemp(prefix="nbt-sim-mgr-")
    os.makedirs(shot_dir, exist_ok=True)
    cache_root = os.environ.get("NBT_SIM_CACHE", DEFAULT_CACHE_ROOT)
    sup = SimSupervisor(target, profile="verify-mgr", cache_root=cache_root, ssh_port=target.default_ssh_port + 21,
                        autostart_ssh=True, fresh_overlay=True, enable_gpu=True, headless_gpu=True)

    def shot(name: str) -> bytes:
        path = os.path.join(shot_dir, name)
        sup.gpu.screenshot(path)
        return open(path, "rb").read()

    def context() -> tuple[int, int, int] | None:
        found = CONTEXT.search(ssh_rc(sup, "cat /tmp/hmi-context", timeout=60.0)[1])
        return tuple(int(x) for x in found.groups()) if found else None  # type: ignore[return-value]

    def ctl(step: str) -> None:
        ssh_ok(sup, f"sim-most ctl {step}", timeout=60.0)

    def until(probe, timeout: float, step: float = 2.0):
        deadline = time.monotonic() + timeout
        while True:
            value = probe()
            if value or time.monotonic() >= deadline:
                return value
            time.sleep(step)

    def debug_log() -> str:
        return ssh_rc(sup, f"cat {DEBUG_LOG}", timeout=60.0)[1]

    sup.start()
    try:
        sup.wait_for_boot(min_count=1, timeout=120.0)
        check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user, target.default_ssh_password,
                           timeout=60.0), "SSH up")
        if ssh_rc(sup, "test -x /opt/hmi/bin/HmiMain3D && test -f /etc/someip/someip.conf")[0] != 0:
            print("SKIPPED: this image has no iDrive or no unit /etc (see verify_phase2b.py)")
            return 0

        print(f"\n=== Gate 1: the release installed ({os.path.basename(release)}) ===", flush=True)
        _, fields, _ = release_info(release)
        ssh_ok(sup, f"mount -uw {target.hmi_partition}")
        rc, out, err = bootstrap_manager(sup, release, release, timeout=300.0)
        check(rc == 0 and "INSTALLED" in out, f"the launcher installs it as the installer does: {(out + err).strip()[:120]}")
        refresh = ssh_rc(sup, f"{LAUNCHER} --refresh-setup", timeout=300.0)
        check(refresh[0] == 0 and "REFRESHED" in refresh[1], f"--refresh-setup: {refresh[1].strip()[:120]}")
        plugin = ssh_ok(sup, f"ls {target.hmi_root}/Plugins/NbtManager; cat {STATE}/hmi.env", timeout=60.0)
        check("libNbtManager.so" in plugin and "NbtManager.manifest" in plugin and "libnbt-capture.so" in plugin,
              "iDrive's plugin folder has the plugin, and its environment file preloads the shim")

        print("\n=== Gate 2: iDrive loads the plugin and the shim ===", flush=True)
        ssh_ok(sup, f"umask 077; : > {DEBUG_LOG}; rm -f /tmp/hmi.log; "
                    "( ( exec </dev/null >/tmp/hmi.log 2>&1; sim-hmi; echo rc=$? ) & ); echo STARTED")
        # Ready: the plugin integrated and the main menu drawn, its focus on the first tile.
        integrated = "integratePluginApplication(UUID: 'NbtManager'"

        def ready() -> bool:
            log = ssh_rc(sup, "cat /tmp/hmi.log", timeout=60.0)[1]
            if "rc=" in log:
                return True
            ctx = context()
            return bool(ctx and ctx[0] == 3 and "shim loaded" in debug_log())

        until(ready, 420.0, 5.0)
        time.sleep(15.0)  # its applications finish starting
        shot("manager_menu.png")
        log = ssh_ok(sup, "cat /tmp/hmi.log", timeout=60.0)
        trace = ssh_ok(sup, "cat /tmp/hmi-trace.log", timeout=300.0)
        preload = [line for line in log.splitlines() if line.startswith("sim-hmi:") and "LD_PRELOAD=" in line]
        check("rc=" not in log and bool(preload) and "libnbt-capture.so" in preload[0],
              f"sim-hmi starts iDrive with the release's environment file: {preload[:1]}")
        check("OK: NbtManager (220)" in trace and re.search(re.escape(integrated) + r", Name: 'NbtManager', Id: \d+\) "
                                                          r"finished, bSuccessful: true", trace) is not None,
              "iDrive loads the plugin (connector 220) and integrates it")
        fid = re.search(r"Assigned new FID (\d+) for <app 'NbtManager', RemoteId: 1>", trace)
        entry = re.search(r"Creating menu entry 1 \(uuid: [^)]*\) for app 'NbtManager' in menu 1 \(hook state 20", trace)
        check(bool(fid) and bool(entry), f"its entry goes into Media/Radio (state 20) as focus {fid.group(1) if fid else '-'}")
        debug = debug_log()
        check("capture diag kind=1 (shim loaded)" in debug and "state=armed" in ssh_rc(sup, f"cat {STATE}/shim-state")[1],
              "the plugin sees its shim in iDrive (capture shim active, armed)")

        print("\n=== Gate 3: opened from iDrive's menu with the controller ===", flush=True)
        entry_fid = int(fid.group(1)) if fid else -1
        for _ in range(3):  # MENU's first tile
            ctl("push")
            if until(lambda: (context() or (0,))[0] == 20, 20.0):
                break
        ctx = context()
        check(bool(ctx) and ctx[0] == 20, f"a press on the first tile opens Media/Radio: {ctx}")
        for _ in range(15):
            ctx = context()
            if ctx and ctx[1] == entry_fid:
                break
            before = ctx
            ctl("turn 1")
            until(lambda: context() != before, 10.0, 1.0)
        ctx = context()
        list_picture = shot("manager_entry.png")
        check(bool(ctx) and ctx[0] == 20 and ctx[1] == entry_fid,
              f"the knob reaches \"App Manager\" in the list: {ctx} (ListIndex {ctx[2] if ctx else '-'})")
        ctl("push")
        shown = until(lambda: "GUI ready" in (d := debug_log()) and "on the panel in place of iDrive" in d, 90.0)
        time.sleep(3.0)
        manager_picture = shot("manager_shown.png")
        debug = debug_log()
        check(bool(shown) and "hold phase 2: show" in debug,
              "a press opens it: the plugin holds iDrive, the manager's window takes the panel")
        check("does not answer" not in debug and "has not returned" not in debug,
              "iDrive answers every focus event of the hold in time")
        check(manager_picture != list_picture, "the panel shows the manager instead of the list")

        print("\n=== Gate 4: the controller reaches the manager, not iDrive ===", flush=True)
        held_at = context()
        for step in ("turn 1", "turn 1", "push"):
            ctl(step)
            time.sleep(4.0)
        debug = debug_log()
        gui = [line for line in debug.splitlines() if " gui[" in line]
        moved = [line for line in gui if "input down" in line or "input up" in line]
        check("capture: controller keys kept from iDrive" in debug and bool(moved) and any("input select" in line for line in gui),
              f"knob and press reach the manager: {len(moved)} move(s), a select")
        check("capture diag kind=3 (held)" in debug, "the shim keeps them from iDrive (held)")
        check(context() == held_at, f"iDrive's focus stays where the hold put it: {held_at}")

        print("\n=== Gate 5: BACK gives the list back to iDrive ===", flush=True)
        ctl("key back")
        closed = until(lambda: "manager closed" in debug_log(), 30.0)
        time.sleep(3.0)
        debug = debug_log()
        back = context()
        shot("manager_back.png")
        check(bool(closed) and "input back" in debug and "iDrive restored" in debug and "exit (closed by the user)" in debug,
              "BACK closes the manager and iDrive's picture comes back")
        check("hold phase 0: release" in debug and back is not None and back[0] == 20 and back[1] == entry_fid,
              f"the hold ends on the entry in Media/Radio: {back}")
        check("FAULT" not in ssh_ok(sup, "cat /tmp/hmi-trace.log", timeout=300.0) and
              "rc=" not in ssh_ok(sup, "cat /tmp/hmi.log", timeout=60.0), "iDrive still runs, no crash")
        print(f"\nALL MANAGER GATES PASSED (manager {fields.get('version', '?')} installed, opened from iDrive's "
              "menu, controlled through the shim and closed)", flush=True)
        return 0
    except Exception:
        try:
            with open(os.path.join(shot_dir, "manager_debug.log"), "w", encoding="utf-8") as fh:
                fh.write(debug_log())
            with open(os.path.join(shot_dir, "manager_hmi_trace.log"), "w", encoding="utf-8") as fh:
                fh.write(ssh_rc(sup, "cat /tmp/hmi-trace.log", timeout=300.0)[1])
            sup.gpu.screenshot(os.path.join(shot_dir, "manager_failed.png"))
            print(f"the manager's log, iDrive's trace and the panel are in {shot_dir}", flush=True)
        except Exception as exc:
            print(f"(no logs or picture: {exc})", flush=True)
        raise
    finally:
        sup.stop()


if __name__ == "__main__":
    raise SystemExit(main())
