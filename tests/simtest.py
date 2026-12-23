# SPDX-License-Identifier: MPL-2.0
"""Shared by the live gate scripts: checks, SSH commands, a manager release."""
from __future__ import annotations

import contextlib
import fcntl
import os
import signal
import struct
import subprocess
import sys
import threading
import time
from typing import Callable, Iterator, Optional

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


Rows = list[bytes]


def read_bmp(path: str) -> tuple[int, int, Rows]:
    """Width, height and the rows from the top, red, green and blue of each point."""
    with open(path, "rb") as fh:
        raw = fh.read()
    start, width, height = struct.unpack_from("<I", raw, 10)[0], *struct.unpack_from("<ii", raw, 18)
    step = struct.unpack_from("<H", raw, 28)[0] // 8
    line = (width * step + 3) & ~3
    rows = []
    for n in range(abs(height)):
        row, out = raw[start + n * line:start + n * line + width * step], bytearray(width * 3)
        out[0::3], out[1::3], out[2::3] = row[2::step], row[1::step], row[0::step]
        rows.append(bytes(out))
    return width, abs(height), rows if height < 0 else rows[::-1]


def changed(a: Rows, b: Rows, top: int = 60) -> int:
    """Points that differ between two pictures, below the line with the clock."""
    count = 0
    for one, other in zip(a[top:], b[top:]):
        if one != other:
            count += sum(1 for x in range(0, len(one), 3)
                         if any(abs(one[x + c] - other[x + c]) > 24 for c in range(3)))
    return count


def chosen_tile(rows: Rows, box: tuple[int, int, int, int]) -> tuple[float, float]:
    """iDrive's overview of its tiles: the part of the chosen tile (left, top, right, bottom)
    that is orange or brown, and the part of the strip below it that is quite black (its floor is
    a dark grey: black there is a shape drawn without its mask)."""
    left, top, right, bottom = box
    points = [tuple(rows[y][3 * x:3 * x + 3]) for y in range(top, bottom, 3) for x in range(left, right, 3)]
    below = [tuple(rows[y][3 * x:3 * x + 3]) for y in range(bottom + 12, bottom + 90, 3) for x in range(left, right, 3)]
    return (sum(r > 60 and r > 2 * g and g >= b for r, g, b in points) / len(points),
            sum(max(p) < 4 for p in below) / len(below))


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


def wav_tone(path: str) -> tuple[int, int, int]:
    """QEMU's WAV of the sound card so far (44-byte header, then s16 stereo): frames,
    frames louder than 64, peak."""
    data = open(path, "rb").read()[44:] if os.path.exists(path) else b""
    samples = memoryview(data[: len(data) // 4 * 4]).cast("h")
    loud = peak = 0
    for i in range(0, len(samples), 2):
        level = max(abs(samples[i]), abs(samples[i + 1]))
        loud += level > 64
        peak = max(peak, level)
    return len(samples) // 2, loud, peak


@contextlib.contextmanager
def NbtLock(unit: str) -> Iterator[None]:
    """NBT's unit is the only x86 QNX machine of this PC while a test runs."""
    if unit != "nbt":
        yield
        return
    path = f"/tmp/user/{os.getuid()}/nbt-qnx-vm.lock"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def side_by_side(script: str, verify: Callable[[str], None], units: list[str], there: list[str], lock) -> int:
    """`verify` for one unit here, for several each in a process of its own, their lines marked."""
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(143))  # with what it started
    units = units or there
    if len(units) == 1:
        begun = time.monotonic()
        with lock(units[0]):
            verify(units[0])
        print(f"\n{units[0]} PASSED in {time.monotonic() - begun:.0f} s", flush=True)
        return 0
    runs = {unit: subprocess.Popen([sys.executable, "-u", script, unit], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True) for unit in units}

    def pass_on(unit: str) -> None:
        for line in runs[unit].stdout or ():
            print(f"{unit:9} | {line}", end="", flush=True)

    readers = [threading.Thread(target=pass_on, args=(unit,)) for unit in units]
    try:
        for reader in readers:
            reader.start()
        for reader in readers:
            reader.join()
    finally:
        for run in runs.values():
            if run.poll() is None:
                run.terminate()
    failed = [unit for unit, run in runs.items() if run.wait()]
    print(f"\n{'FAILED: ' + ', '.join(failed) if failed else 'ALL PASSED'}", flush=True)
    return 1 if failed else 0
