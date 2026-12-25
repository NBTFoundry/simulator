#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Every test of the simulator, before a release of it: those of different units side by side, those
of one unit one after the other. A line for each, its output in the folder printed first.

    tests/run_all.py [--no-setup]      (--no-setup: not the one from a fresh clone, 10 min)

Exit status 0 when all passed. NBT_SIM_CACHE and the releases' variables: tests/verify_app.py."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from simtest import ROOT

from nbtsim import paths

UNITS = {
    "evo": ["verify_boot.py", "verify_screen.py", "verify_idrive.py", "verify_manager.py"],
    "nbt": ["verify_nbt.py", "verify_nbt_idrive.py"],
    "entrynav2": ["verify_entrynav2.py", "verify_entrynav2_manager.py"],
}


def main() -> int:
    out = os.path.join(paths.CACHE_ROOT, "tests", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out)
    print(out, flush=True)
    there = [unit for unit in UNITS if paths.has_image(unit)]
    failed: list[str] = []
    said = threading.Lock()

    def run(name: str, *command: str) -> None:
        begun, log = time.monotonic(), os.path.join(out, f"{name}.log")
        env = dict(os.environ)
        if name != "verify_setup":
            env.setdefault("NBT_SIM_SAVE_SHOTS", os.path.join(out, name))
        lock = ["flock", f"/tmp/user/{os.getuid()}/nbt-qnx-vm.lock"] if name.startswith("verify_nbt") or name.endswith("-nbt") else []
        with open(log, "w", encoding="utf-8") as fh:
            rc = subprocess.run([*lock, *command], cwd=ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT).returncode
        with said:
            print(f"{'passed' if rc == 0 else 'FAILED'}  {name}  {time.monotonic() - begun:.0f} s", flush=True)
            if rc:
                failed.append(name)

    def script(name: str) -> None:
        run(name.removesuffix(".py"), sys.executable, "-u", f"tests/{name}")

    def one_unit(unit: str) -> None:
        for name in UNITS[unit]:
            if name != "verify_entrynav2_manager.py" or os.environ.get("NBT_SIM_ENTRYNAV2_RELEASE"):
                script(name)
        run(f"verify_update-{unit}", sys.executable, "-u", "tests/verify_update.py", "--target", unit)

    os.makedirs(f"/tmp/user/{os.getuid()}", exist_ok=True)
    run("host", "make", "host", "test")
    script("verify_window.py")
    script("verify_app.py")  # these two have every unit running already
    script("verify_use.py")
    if os.environ.get("NBT_SIM_INSTALLER"):
        script("verify_installer.py")
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(one_unit, there))
    if "--no-setup" not in sys.argv:
        script("verify_setup.py")
    for unit in UNITS:
        if unit not in there:
            print(f"NOT TESTED: {unit}, there is no image of it", flush=True)
    print(f"\n{'FAILED: ' + ', '.join(failed) if failed else 'ALL PASSED'}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
