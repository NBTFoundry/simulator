# SPDX-License-Identifier: MPL-2.0
"""The fast start (`nbt-sim app`, `nbt-sim up`): the first start boots the unit, installs the
manager, and saves a snapshot once the screen is up; the next ones go on from there.

The snapshot is of use with what it was saved with only: the image, the release, QEMU and
its command, the compositor. A note beside it says which; anything else boots the unit."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import time
from typing import Callable, Optional

from .gpu import DEFAULT_GPU_BIN, gpu_rpc
from .qemu import SimSupervisor

NAME = "ready"

# The screen is up: a picture (not the boot's, not black) that hardly changes for QUIET
# seconds in which the unit had little to do. NBT Manager's own has a moving part.
COLOURS, OTHER, SAME, QUIET, BUSY = 10, 0.05, 0.02, 6.0, 0.6


def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class ReadyStart:
    def __init__(self, sup: SimSupervisor, release: Optional[str]) -> None:
        self.sup, self.release = sup, release
        self.note = os.path.join(sup.run_dir, "ready.json")
        self.boot_picture: list[bytes] = []

    def made_with(self) -> dict[str, object]:
        qemu = subprocess.run([self.sup.target.qemu_bin, "--version"], capture_output=True, text=True, check=False)
        return {
            "release": _sha256(self.release) if self.release else None,
            "qemu": qemu.stdout.splitlines()[:1],
            # A window and a headless unit differ in where QEMU's sound goes: no part of the unit.
            "command": ["audiodev" if "id=snd0" in word and "," in word else word for word in self.sup.command()],
            "window": _sha256(DEFAULT_GPU_BIN),
            "image": self._image(),
        }

    def _image(self) -> dict[str, int]:
        """When each file the unit is made of was written (`nbt-sim setup` renews some alone)."""
        root = self.sup.cache_dir
        found = {}
        for folder, folders, files in os.walk(root):
            if folder == root:
                folders[:] = [name for name in folders if name != "runs"]
            for name in files:
                path = os.path.join(folder, name)
                found[os.path.relpath(path, root)] = os.stat(path).st_mtime_ns
        return found

    def there(self) -> bool:
        """The snapshot is one of this unit, with this release."""
        try:
            with open(self.note, encoding="utf-8") as fh:
                return bool(json.load(fh) == self.made_with())
        except (OSError, ValueError):
            return False

    def forget(self) -> None:
        if os.path.exists(self.note):
            os.unlink(self.note)

    def save(self) -> None:
        self.forget()
        self.sup.snapshots().save(NAME)
        with open(self.note, "w", encoding="utf-8") as fh:
            json.dump(self.made_with(), fh)

    def booted(self) -> None:
        """The picture so far is the boot's."""
        self.boot_picture = self.picture()

    def wait(self, timeout: float, going_on: Callable[[], bool]) -> bool:
        """Until the screen is up; False: not in that time, or `going_on` said no."""
        deadline = time.monotonic() + timeout
        last, since, busy = self.boot_picture, time.monotonic(), self._cpu()
        while time.monotonic() < deadline and going_on():
            picture, now, cpu = self.picture(), time.monotonic(), self._cpu()
            up = difference(picture, self.boot_picture) > OTHER and len(set(picture)) >= COLOURS
            if not up or difference(picture, last) > SAME or cpu - busy > BUSY * QUIET:
                last, since, busy = picture, now, cpu
            elif now - since >= QUIET:
                return True
            time.sleep(0.5)
        return False

    def picture(self) -> list[bytes]:
        with tempfile.TemporaryDirectory(prefix="nbt-sim-ready-") as folder:
            path = os.path.join(folder, "screen.bmp")
            gpu_rpc(self.sup.gpu_sock, {"cmd": "screenshot", "path": path})
            with open(path, "rb") as fh:
                return some_points(fh.read())

    def _cpu(self) -> float:
        """Seconds of processor time QEMU has used."""
        with open(f"/proc/{self.sup.pid}/stat", encoding="utf-8") as fh:
            fields = fh.read().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def some_points(bmp: bytes) -> list[bytes]:
    """Every 37th point of a screenshot (32-bit BMP), without its top eighth, where the clock is."""
    points = memoryview(bmp)[int.from_bytes(bmp[10:14], "little"):]
    eighth = len(points) // 8 & ~3
    points = points[eighth:] if int.from_bytes(bmp[22:26], "little", signed=True) < 0 else points[:len(points) - eighth]
    return [bytes(points[at:at + 3]) for at in range(0, len(points), 4 * 37)]


def difference(one: list[bytes], other: list[bytes]) -> float:
    """The part of the points that are not the same."""
    if len(one) != len(other):  # none yet
        return 1.0
    return sum(a != b for a, b in zip(one, other)) / max(1, len(one))
