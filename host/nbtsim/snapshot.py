# SPDX-License-Identifier: MPL-2.0
"""Snapshots of a running unit: QEMU's (memory, processors, disks) and, beside it, what the
unit has in the PC's graphics driver (textures, programs: host/gpu/gl_snapshot.c)."""
from __future__ import annotations

import glob
import json
import os
import re
import time
from typing import Optional

from .gpu import gpu_rpc
from .qmp import QmpClient, QmpError


# The image's disks under a run's own layers: a snapshot is of no use with others.
DISKS = ("base.qcow2", "system.qcow2", "data.qcow2", "sim.img")


class Snapshots:
    """`folder`: the run's; `gpu_sock`: its compositor's, None without one."""

    def __init__(self, qmp_sock: str, gpu_sock: Optional[str], folder: str) -> None:
        self.qmp_sock, self.gpu_sock, self.folder = qmp_sock, gpu_sock, folder

    def _gl_file(self, name: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            raise RuntimeError(f"a snapshot's name has letters, digits, '.', '_' and '-' only: {name!r}")
        return os.path.join(self.folder, f"snapshot-{name}.gl")

    def _disks(self) -> dict[str, int]:
        cache = os.path.dirname(os.path.dirname(self.folder))  # <cache>/runs/<profile>
        paths = {name: os.path.join(cache, name) for name in DISKS}
        return {name: os.stat(path).st_mtime_ns for name, path in paths.items() if os.path.exists(path)}

    def _gl(self, command: str, path: str) -> None:
        answer = gpu_rpc(self.gpu_sock or "", {"cmd": command, "path": path}, timeout=60.0)
        if not answer.get("ok"):
            raise RuntimeError(f"the snapshot's graphics: {answer.get('error', answer)}")

    def save(self, name: str) -> float:
        """Milliseconds it took."""
        path = self._gl_file(name)
        with QmpClient(self.qmp_sock, timeout=60.0) as q:
            ran = bool(q.query_status().get("running"))
            begun = time.monotonic()
            q.execute("stop")
            try:
                # The compositor first: it answers what the unit still waits for.
                if self.gpu_sock:
                    self._gl("gl_save", path)
                q.savevm(name)
                with open(path + ".disks", "w", encoding="utf-8") as fh:
                    json.dump(self._disks(), fh)
            finally:
                if ran:
                    q.execute("cont")
            return (time.monotonic() - begun) * 1000.0

    def load(self, name: str) -> float:
        """Milliseconds it took. The unit is not stopped for it: QEMU (10.2) forgets the code it
        has translated only when loadvm itself stops it, and runs the old code otherwise. It
        goes on inside loadvm; the compositor lets it wait until its graphics are there too."""
        path = self._gl_file(name)
        graphics = bool(self.gpu_sock) and os.path.exists(path)
        if os.path.exists(path + ".disks"):
            with open(path + ".disks", encoding="utf-8") as fh:
                if json.load(fh) != self._disks():
                    raise RuntimeError(f"snapshot {name!r} is from before the unit's image was made anew: save it again")
        with QmpClient(self.qmp_sock, timeout=60.0) as q:
            begun = time.monotonic()
            if graphics:
                self._gl("gl_hold", "")
            try:
                q.loadvm(name)
            except QmpError:
                if graphics:
                    self._gl("gl_release", "")
                raise
            if graphics:
                self._gl("gl_load", path)
            return (time.monotonic() - begun) * 1000.0

    def delete(self, name: str) -> None:
        path = self._gl_file(name)
        with QmpClient(self.qmp_sock, timeout=60.0) as q:
            q.delvm(name)
        for file in (path, path + ".disks"):
            if os.path.exists(file):
                os.unlink(file)

    def forget(self) -> None:
        """The files of snapshots whose disk is gone."""
        for file in glob.glob(os.path.join(glob.escape(self.folder), "snapshot-*.gl*")):
            os.unlink(file)

    def names(self) -> list[str]:
        with QmpClient(self.qmp_sock, timeout=30.0) as q:
            return q.list_snapshots()
