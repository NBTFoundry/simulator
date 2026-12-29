# SPDX-License-Identifier: MPL-2.0
"""The updates after this one, as the phone sends them: signed patches, which hold only what changed
(the manager's PROTOCOL.md, "Patch updates"), made with the checkout's tools/patch_package.py."""
from __future__ import annotations

import importlib.util
import os
import struct
import subprocess
from types import ModuleType

from .phone import SimPhone

MAGIC = b"NBTDLT1"
KEYS = os.path.expanduser("~/.local/share/nbt-manager/keys")


def manager_key() -> str:
    return os.environ.get("NBT_SIM_MANAGER_SIGNING_KEY", os.path.join(KEYS, "manager-private.pem"))


def apps_key() -> str:
    return os.environ.get("NBT_SIM_APPS_SIGNING_KEY", os.path.join(KEYS, "test-app-private.pem"))


def taken(phone: SimPhone) -> bool:
    """Whether the manager says that it takes patches."""
    return MAGIC in phone.request("GET", "/v1/manager")[1]


def maker(manager: str) -> ModuleType:
    """The checkout's own patch maker."""
    path = os.path.join(manager, "tools", "patch_package.py")
    spec = importlib.util.spec_from_file_location("patch_package", path)
    if not spec or not spec.loader or not os.path.exists(path):
        raise RuntimeError(f"no patch maker: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def signed(data: bytes, key: str) -> bytes:
    done = subprocess.run(["openssl", "dgst", "-sha256", "-sign", key], input=data, capture_output=True, check=False)
    if done.returncode:
        raise RuntimeError(f"not signed with {key}: {done.stderr.decode('utf-8', 'replace').strip()}")
    return done.stdout


def following(path: str, key: str, out: str, **changes: str) -> str:
    """The same release or package under the next version: these lines of its manifest changed, signed again."""
    with open(path, "rb") as fh:
        raw = fh.read()
    header = 16 if raw[:6] == b"NBTRLS" else 24
    size, signature = struct.unpack(">II", raw[8:16])
    lines = raw[header:header + size].decode("utf-8").splitlines()
    for name, value in changes.items():
        found = [i for i, line in enumerate(lines) if line.startswith(f"{name}=")]
        if len(found) != 1:
            raise RuntimeError(f"{path}: {len(found)} lines {name}=")
        lines[found[0]] = f"{name}={value}"
    manifest = ("\n".join(lines) + "\n").encode()
    head = raw[:8] + struct.pack(">II", len(manifest), signature) + raw[16:header] + manifest
    with open(out, "wb") as fh:
        fh.write(head + signed(head, key) + raw[header + size + signature:])
    return out


def make(manager: str, old: str, new: str, key: str, out: str, other: bool = False) -> str:
    """The patch from `old` to `new`; other: from a version that differs from `old` in its last byte."""
    tool = maker(manager)
    base = tool.Package(old)
    if other:
        base.content = base.content[:-1] + bytes([base.content[-1] ^ 1])
    with open(out, "wb") as fh:
        fh.write(tool.make(base, tool.Package(new), key))
    return out
