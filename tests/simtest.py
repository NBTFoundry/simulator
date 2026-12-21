# SPDX-License-Identifier: MPL-2.0
"""Shared by the live gate scripts: checks, SSH commands, a manager release."""
from __future__ import annotations

import glob
import hashlib
import os
import re
import secrets
import struct
import sys
import threading
import time
from typing import Callable, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))

from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.ssh_util import run_ssh  # noqa: E402

MANAGER_PUBKEY = os.environ.get(
    "NBT_SIM_MANAGER_KEY", os.path.expanduser("~/.local/share/nbt-manager/keys/manager-public.pem")
)
LAUNCHER = "/var/opt/nbt-manager/manager/nbt-manager-launcher"


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS: {msg}", flush=True)


def ssh_rc(
    sup: SimSupervisor, cmd: str, stdin_data: Optional[bytes] = None, timeout: float = 30.0
) -> tuple[int, str, str]:
    res = run_ssh(
        host=sup.target.default_ssh_host,
        port=sup.ssh_port,
        user=sup.target.default_ssh_user,
        password=sup.target.default_ssh_password,
        command=cmd,
        stdin_data=stdin_data,
        login_shell=True,
        timeout=timeout,
    )
    return (
        res.returncode,
        res.stdout.decode("utf-8", errors="replace").replace("\r", ""),
        res.stderr.decode("utf-8", errors="replace").replace("\r", ""),
    )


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


def release_info(nbtr_path: str) -> tuple[bytes, dict[str, str], str]:
    """(launcher, manifest fields, the file's SHA-256) of an NBTRLS1/2/3 release."""
    raw = open(nbtr_path, "rb").read()
    if raw[:8] not in (b"NBTRLS1\n", b"NBTRLS2\n", b"NBTRLS3\n"):
        raise RuntimeError(f"Unsupported release format magic: {raw[:8]!r}")
    manifest_len, sig_len = struct.unpack(">II", raw[8:16])
    fields = dict(
        line.split("=", 1) for line in raw[16 : 16 + manifest_len].decode("utf-8").splitlines() if "=" in line
    )
    start = 16 + manifest_len + sig_len
    launcher = raw[start : start + int(fields["launcher_size"])]
    if hashlib.sha256(launcher).hexdigest() != fields["launcher_sha256"]:
        raise RuntimeError("Embedded launcher SHA-256 mismatch")
    return launcher, fields, hashlib.sha256(raw).hexdigest()


def evo_release() -> str:
    """NBT_SIM_EVO_RELEASE, else the newest ~/.cache/nbt-sim/releases/nbt-manager-<version>.nbtr."""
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


def bootstrap_manager(
    sup: SimSupervisor, launcher_from: str, release: str, timeout: float = 120.0
) -> tuple[int, str, str]:
    """As the installer does: the launcher of `launcher_from` uploaded, then
    `--bootstrap-manager` with the public key and `release` on its input."""
    launcher, _, _ = release_info(launcher_from)
    _, fields, sha = release_info(release)
    key = open(MANAGER_PUBKEY, "rb").read()
    rel = open(release, "rb").read()
    staging = f"/tmp/nbt-manager-{secrets.token_hex(12)}"
    ssh_ok(
        sup,
        f"umask 077; mkdir {staging} && cat > {staging}/launcher && chmod 700 {staging}/launcher",
        stdin_data=launcher,
    )
    try:
        return ssh_rc(
            sup,
            f"{staging}/launcher --bootstrap-manager {len(key)} {len(rel)} {fields['compat']} {sha}",
            stdin_data=key + rel,
            timeout=timeout,
        )
    finally:
        ssh_rc(sup, f"rm -rf {staging}")
