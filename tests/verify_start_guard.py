#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""An iDrive that crashes soon after its start does not restart the NBT EVO for ever.

The unit's own iDrive with a release's plugin in it (docs/hmi-restart.md of the manager, "When
iDrive ends"), stopped as a crash would stop it:

  1. a crash is on the disk before iDrive's watchdog would restart the unit (10 s), and survives
     that restart;
  2. after the second in a row iDrive starts without the plugin's work and runs;
  3. the next start tries it again; it crashes: off from then on, and the launcher says so;
  4. an update by the installer switches it on again, also when the unit restarts right after it;
  5. an iDrive that stands still is noted too, and taken back for good when it goes on;
  6. starts cut short by the ignition count for nothing.

  python3 tests/verify_start_guard.py             # 1 to 4 and 5 to 6 on a unit each, side by side
  python3 tests/verify_start_guard.py crashes     # 1 to 4; pauses: 5 and 6

  NBT_SIM_EVO_RELEASE, NBT_SIM_CACHE, NBT_SIM_SAVE_SHOTS   as verify_manager.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from nbtsim.paths import image_root  # noqa: E402
from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.ssh_util import wait_for_ssh  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402
from simtest import (  # noqa: E402
    LAUNCHER, bootstrap_manager, check, evo_release, release_info, ssh_ok, ssh_rc, wait_until)

STATE = "/var/opt/nbt-manager/state/manager"
NORMAL, PASSIVE, TRYING, OFF = range(4)
WATCHDOG = 10.0  # seconds from iDrive's last sign of life to the restart of the unit
PARTS = {"crashes": 36, "pauses": 37}  # and their SSH ports, after the unit's own


def main() -> int:
    if sys.argv[1:]:
        return verify(sys.argv[1])
    if b"--watch-idrive" not in release_info(evo_release())[0]:
        print("summary: SKIPPED, a release from before the guard")
        return 0
    begun = time.monotonic()
    runs = [subprocess.Popen([sys.executable, "-u", os.path.abspath(__file__), part]) for part in PARTS]
    failed = [part for part, run in zip(PARTS, runs) if run.wait() != 0]
    print(f"\nsummary: start guard {'FAILED: ' + ', '.join(failed) if failed else 'OK'} "
          f"({time.monotonic() - begun:.0f} s)", flush=True)
    return 1 if failed else 0


def verify(part: str) -> int:
    target = get_target("evo")
    release = evo_release()
    shot_dir = os.environ.get("NBT_SIM_SAVE_SHOTS") or tempfile.mkdtemp(prefix="nbt-sim-guard-")
    os.makedirs(shot_dir, exist_ok=True)
    cache_root = os.environ.get("NBT_SIM_CACHE") or image_root("evo")
    sup = SimSupervisor(target, profile=f"verify-guard-{part}", cache_root=cache_root,
                        ssh_port=target.default_ssh_port + PARTS[part],
                        autostart_ssh=True, fresh_overlay=True, enable_gpu=True, headless_gpu=True)

    def record() -> list[int]:
        """Stage, points, crashes, start and iDrive's pid; empty: none."""
        text = ssh_rc(sup, f"cat {STATE}/idrive-start 2>/dev/null")[1].split()
        return [int(x) for x in text[1:]] if len(text) == 6 and text[0] == "v1" else []

    def noted() -> bool:
        return ssh_rc(sup, f"test -e {STATE}/idrive-crashed")[0] == 0

    def status() -> str:
        return ssh_ok(sup, f"{LAUNCHER} --plugin-status").strip()

    def idrive() -> int:
        """iDrive started; its record once the plugin wrote it."""
        before = record()
        ssh_ok(sup, "rm -f /tmp/hmi.log; ( ( exec </dev/null >/tmp/hmi.log 2>&1; sim-hmi; echo rc=$? ) & ); echo STARTED")
        if not wait_until(lambda: bool(record()) and record() != before, 240.0, 1.0):
            raise RuntimeError("the plugin recorded no start of iDrive")
        return record()[0]

    def signal(name: str) -> None:
        ssh_ok(sup, f"kill -{name} {record()[4]}")

    def crash() -> float:
        """iDrive killed; the seconds until that is on the disk: the launcher beside iDrive ends when
        it is. The file is there a moment before: with the unit restarted at that moment, one note
        in six was lost."""
        # From the plugin's first poll on, as it would be in the car.
        if not wait_until(lambda: ssh_rc(sup, "test -s /dev/shmem/nbt-manager.plugin-beat")[0] == 0, 120.0, 1.0):
            raise RuntimeError("the plugin never polled")
        signal("SEGV")
        since = time.monotonic()
        if not wait_until(noted, 30.0, 0.5):
            raise RuntimeError(f"no crash noted: record {record()}")
        if not wait_until(lambda: "--watch-idrive" not in ssh_ok(sup, "pidin -f aA"), 30.0, 0.1):
            raise RuntimeError("the launcher beside iDrive did not end after its note")
        return time.monotonic() - since

    def restart() -> None:
        """The whole unit, at once, as the watchdog does it: nothing is written out first."""
        count = sup.boot_count()
        with sup.qmp() as q:
            q.system_reset()
        sup.wait_for_boot(min_count=count + 1, timeout=120.0)
        up()

    def up() -> None:
        check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user,
                           target.default_ssh_password, timeout=60.0), "SSH up")

    def crashes() -> None:
        check(idrive() == NORMAL, "the first start has the plugin")
        took = crash()
        check(took < WATCHDOG, f"a crash is on the disk {took:.1f} s after it")
        restart()
        check(noted() and record()[0] == NORMAL, "the note survives the restart that follows")

        check(idrive() == NORMAL and record()[2] == 1 and not noted(), "the next start has the plugin again, one crash counted")
        crash()
        check(idrive() == PASSIVE and status() == "PLUGIN paused-after-crashes",
              f"after the second crash iDrive starts without the plugin's work: {status()}")
        check(ssh_rc(sup, f"test -e {STATE}/hmi.env")[0] != 0, "and the next one without the capture shim")
        time.sleep(20.0)
        check(ssh_rc(sup, "test -e /dev/shmem/nbt-manager.plugin-beat")[0] != 0 and
              "rc=" not in ssh_ok(sup, "cat /tmp/hmi.log"), "iDrive runs, the plugin does nothing in it")
        ssh_rc(sup, "slay -s KILL HmiMain3D")  # its exit status is how many it ended

        check(idrive() == TRYING, "the start after it tries the plugin again")
        crash()
        for _ in range(2):
            check(idrive() == OFF and status() == "PLUGIN off-after-crashes", f"that crashes too: off ({status()})")
            ssh_rc(sup, "slay -s KILL HmiMain3D")  # its exit status is how many it ended
            time.sleep(1.0)

        ssh_ok(sup, f"mount -uw {target.hmi_partition}")  # as the installer: read-only again since the restart
        ssh_ok(sup, f"{LAUNCHER} --refresh-setup", timeout=300.0)
        check(not record(), "the installer's update forgets it")
        restart()
        check(idrive() == NORMAL and record()[3] == 1 and status() == "PLUGIN loaded",
              "and the plugin works again, although the unit restarted at once")

    def pauses() -> None:
        check(idrive() == NORMAL, "a start with the plugin")
        wait_until(lambda: ssh_rc(sup, "test -s /dev/shmem/nbt-manager.plugin-beat")[0] == 0, 120.0, 1.0)
        signal("STOP")
        since = time.monotonic()
        check(wait_until(noted, 30.0, 0.5) and time.monotonic() - since < WATCHDOG,
              f"iDrive standing still is noted {time.monotonic() - since:.1f} s later")
        signal("CONT")
        check(wait_until(lambda: not noted(), 30.0, 0.5), "and taken back when it goes on")

        for _ in range(2):  # the ignition: the unit stops with iDrive running
            restart()
            check(idrive() == NORMAL and record()[2] == 0, f"a start cut short is no crash: {record()}")

    sup.start()
    try:
        sup.wait_for_boot(min_count=1, timeout=120.0)
        up()
        if ssh_rc(sup, "test -x /opt/hmi/bin/HmiMain3D && test -f /etc/someip/someip.conf")[0] != 0:
            print("SKIPPED: this image has no iDrive or no unit /etc (see verify_idrive.py)")
            return 0
        ssh_ok(sup, f"mount -uw {target.hmi_partition}")
        rc, out, err = bootstrap_manager(sup, release, release, timeout=300.0)
        check(rc == 0 and "INSTALLED" in out, f"installed: {(out + err).strip()[:120]}")

        (crashes if part == "crashes" else pauses)()
        print(f"{part}: OK", flush=True)
        return 0
    except Exception:
        try:
            with open(os.path.join(shot_dir, f"guard-{part}.log"), "w", encoding="utf-8") as fh:
                fh.write(ssh_rc(sup, f"ls -l {STATE}; cat {STATE}/idrive-*; cat /tmp/hmi.log; pidin ar; cat /tmp/hmi-trace.log",
                                timeout=300.0)[1])
            print(f"the unit's files and iDrive's trace are in {shot_dir}", flush=True)
        except Exception as exc:
            print(f"(no logs: {exc})", flush=True)
        raise
    finally:
        sup.stop()


if __name__ == "__main__":
    raise SystemExit(main())
