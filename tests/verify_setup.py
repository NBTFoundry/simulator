#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""README from its first line, as somebody new: a fresh clone in an empty home folder, ./setup.sh
with the input folders alone, then the commands README shows, on every unit. What is committed is
what is tested. Nothing of this PC's own simulator is used or changed; about 10 minutes, most of it
building.

    tests/verify_setup.py [evo] [nbt] [entrynav2]      (default: what this PC's setup knows)

The folders are this PC's (~/.config/nbt-sim/settings.json). NBT_SIM_ENTRYNAV2_RELEASE: a manager for
the EntryNav2, until one is published."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

from simtest import NbtLock, ROOT, check

from nbtsim import paths
from nbtsim.targets import get_target

NEEDS = {"evo": ("qnx", "firmware"), "nbt": ("qnx", "psdzdata"), "entrynav2": ("psdzdata",)}
PORT = 60


def readme_commands(readme: str) -> list[str]:
    """The block under "Test an application": each line's command."""
    block = re.search(r"## Test an application\n.*?```sh\n(.*?)```", readme, re.S)
    assert block, "README has no commands under 'Test an application'"
    return [line.split("#")[0].strip() for line in block[1].splitlines() if line.split("#")[0].strip()]


def main() -> int:
    known = paths.settings()
    units = sys.argv[1:] or [unit for unit, needs in NEEDS.items() if all(known.get(name) for name in needs)]
    folders = {name for unit in units for name in NEEDS[unit]}
    if subprocess.run(["git", "-C", ROOT, "status", "--porcelain"], capture_output=True).stdout:
        print("note: what is not committed is not tested", flush=True)
    # Not in /tmp: a kernel and three units' disks.
    os.makedirs(paths.CACHE_ROOT, exist_ok=True)
    work = tempfile.mkdtemp(prefix="fresh-", dir=paths.CACHE_ROOT)
    home, clone = os.path.join(work, "home"), os.path.join(work, "simulator")
    os.makedirs(home)
    env = {"HOME": home, "PATH": os.environ["PATH"], "LANG": os.environ.get("LANG", "C.UTF-8"),
           "GIT_SSH_COMMAND": "false"}  # no key at GitHub: HTTPS

    def run(what: str, command: list[str], timeout: float, **more: str) -> str:
        begun = time.monotonic()
        done = subprocess.run(command, cwd=clone, env={**env, **more}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace", timeout=timeout)
        took = time.monotonic() - begun
        check(done.returncode == 0, f"{what} ({took:.0f} s)" + (f"\n{done.stdout[-4000:]}" if done.returncode else ""))
        return done.stdout

    def use(unit: str) -> None:
        with NbtLock(unit):
            name = f"{unit:9} "
            manager = os.environ.get("NBT_SIM_ENTRYNAV2_RELEASE", "") if unit == "entrynav2" else ""
            try:
                for command in commands:
                    words = command.split()
                    if words[1] == "up":
                        words += ["--ssh-port", str(get_target(unit).default_ssh_port + PORT)] + (["--release", manager] if manager else [])
                    elif unit == "entrynav2" and not manager and words[1] in ("open", "install", "log", "leave"):
                        continue  # nothing is published for it yet
                    elif unit == "entrynav2" and "doom" in words[2:]:
                        continue  # nor an application: the published ones refuse this unit
                    said = run(name + command, words, 300.0, NBT_SIM_TARGET=unit)
                    if words[1] == "up":
                        check("ready" in said and ("NBT Manager not" not in said or unit == "entrynav2"), name + said.strip().splitlines()[-1])
                    if words[1] == "screenshot":
                        check("non_blank=True" in said, name + "there is a picture")
            finally:
                subprocess.run(["./bin/nbt-sim", "down"], cwd=clone, env={**env, "NBT_SIM_TARGET": unit}, capture_output=True)

    try:
        subprocess.run(["git", "clone", "-q", "--no-local", ROOT, clone], check=True)
        with open(os.path.join(clone, "README.md"), encoding="utf-8") as fh:
            commands = readme_commands(fh.read())
        run("./setup.sh", ["./setup.sh", *(word for name in sorted(folders) for word in (f"--{name}", known[name])),
                           "--units", ",".join(units)], 3000.0)
        menu = os.path.join(home, ".local/share/applications")
        check(len(os.listdir(menu)) >= len(units), "the units are in the application menu")
        if "nbt" in units:
            check(paths.has_idrive(os.path.join(home, ".cache/nbt-sim/nbt")), "NBT has its iDrive")
        run("./setup.sh again, without the folders", ["./setup.sh"], 1200.0)
        with ThreadPoolExecutor(len(units)) as pool:
            list(pool.map(use, units))
    except BaseException:
        print(f"kept: {work}", flush=True)
        raise
    shutil.rmtree(work)
    print("\nFROM SCRATCH: PASSED", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
