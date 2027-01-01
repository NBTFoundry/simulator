# SPDX-License-Identifier: MPL-2.0
"""NBT Manager releases in the simulator: what a release holds, the newest one in the
cache, and installing one as the installer does."""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import secrets
import struct
import urllib.request
from typing import Optional

from . import paths
from .qemu import SimSupervisor
from .ssh_util import run_ssh

LAUNCHER = "/var/opt/nbt-manager/manager/nbt-manager-launcher"
RELEASES = os.path.join(paths.CACHE_ROOT, "releases")
# What a release's file name ends with for each unit: nbt-manager-<version><suffix>.nbtr.
SUFFIX = {"evo": "", "nbt": "-x86", "entrynav2": "-entrynav2"}


ACTIVATION = "/var/opt/nbt-manager/state/manager/activation"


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
    if res.returncode and sup.graphics_lost():
        raise RuntimeError(sup.graphics_lost())
    return (
        res.returncode,
        res.stdout.decode("utf-8", errors="replace").replace("\r", ""),
        res.stderr.decode("utf-8", errors="replace").replace("\r", ""),
    )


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


def newest_release(target: str = "evo") -> Optional[str]:
    """The unit's newest release in ~/.cache/nbt-sim/releases, or None."""
    pattern = re.compile(r"nbt-manager-([0-9.]+)" + SUFFIX[target] + r"\.nbtr$")

    def version(p: str) -> tuple[int, ...]:
        found = pattern.search(p)
        return tuple(int(x) for x in found.group(1).split(".")) if found else ()

    found = [p for p in glob.glob(os.path.join(RELEASES, "nbt-manager-*.nbtr")) if version(p)]
    return max(found, key=version) if found else None


REPOSITORY = "NBTFoundry/manager"
DOWNLOADS = f"https://github.com/{REPOSITORY}/releases/download"
PUBLIC_KEY = os.path.join(RELEASES, "manager-public.pem")


def manager_public_key(release: str = "") -> str:
    """The key a release is signed for: NBT_SIM_MANAGER_KEY, the manager-public.pem beside it (the
    downloaded ones have it), the one of a developer's own builds, or the published releases'."""
    own = os.path.expanduser("~/.local/share/nbt-manager/keys/manager-public.pem")
    beside = os.path.join(os.path.dirname(os.path.abspath(release)), "manager-public.pem")
    path = os.environ.get("NBT_SIM_MANAGER_KEY") or next(filter(os.path.exists, (*([beside] if release else []), own)), PUBLIC_KEY)
    if not os.path.exists(path):
        if path != PUBLIC_KEY:
            raise RuntimeError(f"NBT_SIM_MANAGER_KEY: no file {path}")
        fetch_public_key("main")  # a release given as a file before any was downloaded
    return path


def fetch_public_key(ref: str) -> None:
    """The key of the published releases, into the cache."""
    try:
        with urllib.request.urlopen(f"https://raw.githubusercontent.com/{REPOSITORY}/{ref}/release/manager-public.pem",
                                    timeout=60) as response:
            key = response.read()
    except OSError as err:
        raise RuntimeError(f"no public key of NBT Manager's releases, and none could be downloaded: {err}") from err
    os.makedirs(RELEASES, exist_ok=True)
    with open(PUBLIC_KEY + ".part", "wb") as out:
        out.write(key)
    os.replace(PUBLIC_KEY + ".part", PUBLIC_KEY)


def newest_version() -> str:
    """The newest published NBT Manager, betas included."""
    with urllib.request.urlopen(f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=20", timeout=60) as response:
        found = [r["tag_name"][1:] for r in json.load(response) if re.fullmatch(r"v\d+\.\d+\.\d+", r["tag_name"])]
    if not found:
        raise RuntimeError("no published NBT Manager release found")
    return max(found, key=lambda v: tuple(map(int, v.split("."))))


def fetch_release(version: str, target: str = "evo") -> str:
    """A published release (vX.Y.Z on NBTFoundry/manager) in the cache, checked against the
    release's SHA256SUMS; its path."""
    version = version.lstrip("v")
    name = f"nbt-manager-{version}{SUFFIX[target]}.nbtr"
    path = os.path.join(RELEASES, name)
    with urllib.request.urlopen(f"{DOWNLOADS}/v{version}/SHA256SUMS", timeout=60) as response:
        sums = response.read().decode("utf-8", "replace")
    wanted = next((line.split()[0] for line in sums.splitlines() if line.split()[-1:] == [name]), "")
    if not wanted:
        raise RuntimeError(f"NBT Manager {version} is not published for this unit")
    os.makedirs(RELEASES, exist_ok=True)
    if not os.path.exists(PUBLIC_KEY):
        fetch_public_key(f"v{version}")
    if os.path.exists(path) and hashlib.sha256(open(path, "rb").read()).hexdigest() == wanted:
        return path
    with urllib.request.urlopen(f"{DOWNLOADS}/v{version}/{name}", timeout=300) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != wanted:
        raise RuntimeError(f"{name}: SHA-256 differs from the release's SHA256SUMS")
    with open(path + ".part", "wb") as out:
        out.write(data)
    os.replace(path + ".part", path)
    return path


def bootstrap_manager(
    sup: SimSupervisor, launcher_from: str, release: str, timeout: float = 120.0
) -> tuple[int, str, str]:
    """As the installer does: the launcher of `launcher_from` uploaded, then
    `--bootstrap-manager` with the public key and `release` on its input."""
    launcher, _, _ = release_info(launcher_from)
    _, fields, sha = release_info(release)
    key = open(manager_public_key(release), "rb").read()
    rel = open(release, "rb").read()
    staging = f"/tmp/nbt-manager-{secrets.token_hex(12)}"
    rc, out, err = ssh_rc(
        sup,
        f"umask 077; mkdir {staging} && cat > {staging}/launcher && chmod 700 {staging}/launcher",
        stdin_data=launcher,
    )
    if rc != 0:
        return rc, out, err
    try:
        return ssh_rc(
            sup,
            f"{staging}/launcher --bootstrap-manager {len(key)} {len(rel)} {fields['compat']} {sha}",
            stdin_data=key + rel,
            timeout=timeout,
        )
    finally:
        ssh_rc(sup, f"rm -rf {staging}")


def update_manager(sup: SimSupervisor, release: str, timeout: float = 300.0) -> tuple[int, str, str]:
    """The installer's Update: the release's own launcher stages it (`PENDING`) and
    refreshes the set-up (`REFRESHED`); the installed launcher is never run."""
    launcher, _, sha = release_info(release)
    rel = open(release, "rb").read()
    staging = f"/tmp/nbt-manager-{secrets.token_hex(12)}"
    rc, out, err = ssh_rc(
        sup,
        f"umask 077; mkdir {staging} && cat > {staging}/launcher && chmod 700 {staging}/launcher",
        stdin_data=launcher,
    )
    if rc != 0:
        return rc, out, err
    try:
        rc, out, err = ssh_rc(sup, f"{staging}/launcher --stage-update {len(rel)} {sha}", stdin_data=rel,
                              timeout=timeout)
        if rc != 0 or "PENDING" not in out:
            return rc or 1, out, err
        return ssh_rc(sup, f"{staging}/launcher --refresh-setup", timeout=timeout)
    finally:
        ssh_rc(sup, f"rm -rf {staging}")


def number_of(sequence: int) -> str:
    """The version a sequence stands for: a release's own, or for a checkout's build (sim-<commit>, its
    sequence the time) one above every release's."""
    return f"{sequence // 1000000}.{sequence // 1000 % 1000}.{sequence % 1000}"


def installed_version(sup: SimSupervisor) -> str:
    """The version the unit runs, as its manager recorded it; an update counts once it was opened.
    "": none, or one that was never finished."""
    record = ssh_rc(sup, f"cat {ACTIVATION} 2>/dev/null")[1]
    fields = dict(line.split("=", 1) for line in record.splitlines() if "=" in line)
    number = int(fields.get("sequence", "0"))
    if fields.get("phase") != "stable" or not number:
        return ""
    return number_of(number)


def install_manager(sup: SimSupervisor, release: str) -> str:
    """The release put on the unit as the installer does it, an update when a manager is there
    already; its version. iDrive loads it at its next start."""
    version = release_info(release)[1].get("version", "?")
    linux = sup.target.os == "linux"
    if linux:
        ssh_rc(sup, "mount -o remount,rw /")  # the plugin's folder; the installer does the same
    elif sup.target.hmi_partition:
        ssh_rc(sup, f"mount -uw {sup.target.hmi_partition}")
    try:
        if ssh_rc(sup, f"test -e {LAUNCHER}")[0] == 0:
            rc, out, err = update_manager(sup, release)
        else:
            rc, out, err = bootstrap_manager(sup, release, release, timeout=300.0)
            if rc != 0 or "INSTALLED" not in out:
                raise RuntimeError(f"NBT Manager {version} not installed: {(out + err).strip()[:200]}")
            if linux:
                return version  # all of its set-up is in the installation
            rc, out, err = ssh_rc(sup, f"{LAUNCHER} --refresh-setup", timeout=300.0)
        if rc != 0 or "REFRESHED" not in out:
            raise RuntimeError(f"NBT Manager {version}: set-up failed: {(out + err).strip()[:200]}")
        return version
    finally:
        if linux:
            ssh_rc(sup, "sync; mount -o remount,ro /")
