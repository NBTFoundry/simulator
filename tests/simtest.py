# SPDX-License-Identifier: MPL-2.0
"""Shared by the live gate scripts: checks, SSH commands, a manager release."""
from __future__ import annotations

import os
import sys
import threading
import time
from typing import Callable, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))

from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.manager import (  # noqa: E402,F401  (the gates import these from here)
    LAUNCHER, bootstrap_manager, manager_public_key, newest_release, release_info, ssh_rc)


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS: {msg}", flush=True)


def ssh_ok(sup: SimSupervisor, cmd: str, stdin_data: Optional[bytes] = None, timeout: float = 60.0) -> str:
    rc, out, err = ssh_rc(sup, cmd, stdin_data=stdin_data, timeout=timeout)
    if rc != 0:
        raise RuntimeError(f"SSH command failed (rc={rc}): {cmd}\nSTDOUT:\n{out}\nSTDERR:\n{err}")
    return out


def wait_until(probe: Callable[[], bool], timeout: float, step: float = 0.25) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if probe():
            return True
        time.sleep(step)
    return probe()


class Background:
    """An SSH command running while the test looks at the guest."""

    def __init__(self, sup: SimSupervisor, cmd: str, timeout: float = 60.0) -> None:
        self.result: tuple[int, str, str] = (-1, "", "not finished")
        self._thread = threading.Thread(target=self._run, args=(sup, cmd, timeout), daemon=True)
        self._thread.start()

    def _run(self, sup: SimSupervisor, cmd: str, timeout: float) -> None:
        try:
            self.result = ssh_rc(sup, cmd, timeout=timeout)
        except Exception as exc:  # a timeout: reported as the command's failure
            self.result = (-1, "", str(exc))

    def join(self, timeout: float = 60.0) -> tuple[int, str, str]:
        self._thread.join(timeout)
        return self.result


def evo_release() -> str:
    """NBT_SIM_EVO_RELEASE, else the newest ~/.cache/nbt-sim/releases/nbt-manager-<version>.nbtr."""
    path = os.environ.get("NBT_SIM_EVO_RELEASE") or newest_release()
    if not path:
        raise SystemExit("No Evo release: set NBT_SIM_EVO_RELEASE or put one in ~/.cache/nbt-sim/releases")
    return path
