# SPDX-License-Identifier: MPL-2.0
"""`nbt-sim init`: build guest binaries, IFS, U-Boot pflash env, SSH keys, and base.qcow2."""
from __future__ import annotations

import ctypes
import ctypes.util
import glob
import os
import re
import shutil
import subprocess
import tempfile
from typing import Iterable, Optional

from . import entrynav2, multiboot, paths
from .qcow2 import build_base_qcow2
from .targets.base import TargetSpec
from .uboot import write_pflash_env

REPO_ROOT = paths.ROOT


def target_cache_dir(target: TargetSpec, cache_root: str = paths.CACHE_ROOT) -> str:
    return os.path.join(os.path.abspath(cache_root), target.id)


def _des_crypt(password: str, salt: str = "nb") -> str:
    lib_name = ctypes.util.find_library("crypt") or "libcrypt.so.1"
    lib = ctypes.CDLL(lib_name)
    lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    lib.crypt.restype = ctypes.c_char_p
    res = lib.crypt(password.encode("utf-8"), salt[:2].encode("ascii"))
    if not res:
        raise RuntimeError("libcrypt crypt() returned NULL")
    return res.decode("ascii")


def _generate_shadow_file(path: str, root_password: str) -> None:
    # Clean-room DES shadow entry (QNX 6.5 standard crypt() format).
    # Never copy /etc/shadow from a real car dump.
    hashed = _des_crypt(root_password, "nb")
    lines = [
        f"root:{hashed}:0:0:0",
        "shell:*:0:0:0",
        "sys:*:0:0:0",
        "mm:*:0:0:0",
        "nav:*:0:0:0",
        "scp:*:0:0:0",
        "hmi:*:0:0:0",
        "pd:*:0:0:0",
        "browser:*:0:0:0",
        "conn:*:0:0:0",
    ]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


def _generate_ssh_host_keys(ssh_dir: str) -> None:
    os.makedirs(ssh_dir, mode=0o755, exist_ok=True)
    rsa_key = os.path.join(ssh_dir, "ssh_host_rsa_key")
    dsa_key = os.path.join(ssh_dir, "ssh_host_dsa_key")
    if not os.path.exists(rsa_key):
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "rsa", "-b", "2048", "-m", "PEM", "-N", "", "-f", rsa_key],
            check=True,
        )
        os.chmod(rsa_key, 0o600)
    if not os.path.exists(dsa_key):
        # Generate legacy ssh-dss if supported by OpenSSH; otherwise copy RSA key as fallback
        res = subprocess.run(
            ["ssh-keygen", "-q", "-t", "dsa", "-m", "PEM", "-N", "", "-f", dsa_key],
            capture_output=True,
        )
        if res.returncode != 0:
            # OpenSSH 10+ dropped DSA keygen; omit or use RSA-only in sshd_config.
            if os.path.exists(dsa_key):
                os.unlink(dsa_key)
        else:
            os.chmod(dsa_key, 0o600)


def _stage_etc(target: TargetSpec, etc_dir: str, keys_dir: str) -> None:
    shutil.copytree(os.path.join(REPO_ROOT, "guest", "common", "etc"), etc_dir, dirs_exist_ok=True)
    _generate_shadow_file(os.path.join(etc_dir, "shadow"), target.default_ssh_password)
    ssh_dst = os.path.join(etc_dir, "ssh")
    os.makedirs(ssh_dst, exist_ok=True)
    for fname in ("ssh_host_rsa_key", "ssh_host_rsa_key.pub", "ssh_host_dsa_key", "ssh_host_dsa_key.pub"):
        src = os.path.join(keys_dir, fname)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(ssh_dst, fname))
    # If OpenSSH dropped DSA generation, comment out the DSA HostKey line cleanly.
    if not os.path.exists(os.path.join(ssh_dst, "ssh_host_dsa_key")):
        cfg_path = os.path.join(ssh_dst, "sshd_config")
        with open(cfg_path, "r", encoding="utf-8") as f:
            txt = f.read()
        txt = txt.replace("HostKey /etc/ssh/ssh_host_dsa_key\n", "")
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write(txt)


def lacks_files(said: str) -> bool:
    """A file mkifs does not find is a warning to it, and a program missing on the unit."""
    return re.search(r"Host file '.*' missing", said) is not None


def build_ifs(
    target: TargetSpec,
    qnx_tools: str,
    out_ifs: str,
    keys_dir: str,
    autostart_ssh: bool = True,
    boot_mode: str = "normal",
    quiet: bool = False,
) -> None:
    """Build guest binaries (via Makefile) and QNX mkifs image."""
    paths.make(f"TARGET={target.id}", f"QNX65_TOOLS={qnx_tools}",
               f"NBT_SIM_RAM_BYTES={hex(target.ram_mb * 1024 * 1024)}", "all", quiet=quiet)

    build_dir = os.path.join(REPO_ROOT, "build", target.id)
    with tempfile.TemporaryDirectory(prefix="nbt-sim-ifs-") as work:
        for name in target.target_bins + (
            "OnOffDSICommander",
            "starter-ctl",
            "ivshmem-probe",
            "starter-sim",
            "sim-screen",
            "libscreen.so.1",
            "libEGL.so.1",
            "libGLESv2.so.1",
        ):
            os.makedirs(os.path.dirname(os.path.join(work, name)), exist_ok=True)
            shutil.copy2(os.path.join(build_dir, name), os.path.join(work, name))
        scripts = os.path.join(REPO_ROOT, "guest", target.id, "scripts")
        if os.path.isdir(scripts):
            shutil.copytree(scripts, os.path.join(work, "scripts"))
        shutil.copy2(os.path.join(REPO_ROOT, "guest", "common", "boot.sh.in"), os.path.join(work, "boot.sh"))
        os.chmod(os.path.join(work, "boot.sh"), 0o755)

        _stage_etc(target, os.path.join(work, "etc"), keys_dir)

        # The target's head (bootstrap and script), the shared body, the target's tail.
        tmpl = ""
        for part in (
            os.path.join("guest", target.id, "image.head.in"),
            os.path.join("guest", "common", "image.body.in"),
            os.path.join("guest", target.id, "image.tail.in"),
        ):
            with open(os.path.join(REPO_ROOT, part), "r", encoding="utf-8") as f:
                tmpl += f.read()

        # Drop DSA key lines from image.build if OpenSSH didn't generate DSA keys.
        if not os.path.exists(os.path.join(work, "etc", "ssh", "ssh_host_dsa_key")):
            tmpl = "\n".join(
                ln for ln in tmpl.splitlines() if "ssh_host_dsa_key" not in ln
            ) + "\n"

        rendered = (
            tmpl.replace("@WORK@", work)
            .replace("@GUEST@", os.path.join(REPO_ROOT, "guest", target.id))
            .replace("@HOSTNAME@", target.hostname)
            .replace("@AUTOSTART_SSH@", "1" if autostart_ssh else "0")
            .replace("@BOOT_MODE@", boot_mode)
        )
        build_file = os.path.join(work, "image.build")
        with open(build_file, "w", encoding="utf-8") as f:
            f.write(rendered)

        ifs_tmp = os.path.join(work, "ifs.bin")
        cmd = (
            f'. "{qnx_tools}/env.sh" && cd "{work}" && '
            f'T="$QNX_TARGET/{target.qnx_cpu}" && '
            f'MKIFS_PATH="$PWD:$T/boot/sys:$T/bin:$T/sbin:$T/usr/bin:$T/usr/sbin:$T/usr/libexec:$T/lib:$T/usr/lib:$T/lib/dll" '
            f'mkifs image.build ifs.bin'
        )
        res = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True)
        if res.returncode != 0 or lacks_files(res.stdout + res.stderr):
            raise RuntimeError(f"mkifs failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")
        os.makedirs(os.path.dirname(os.path.abspath(out_ifs)), exist_ok=True)
        shutil.copy2(ifs_tmp, out_ifs)
        if not target.uses_uboot:
            multiboot.wrap_file(out_ifs)


def refuse_in_use(cache: str) -> None:
    """An image is not replaced under a unit that runs from it, somebody's test perhaps."""
    from .qemu import locked  # it imports this module

    busy = [os.path.basename(os.path.dirname(lock)) for lock in sorted(glob.glob(os.path.join(cache, "runs", "*", "lock")))
            if locked(lock)]
    if busy:
        raise RuntimeError(f"a unit runs from {cache} (profile {', '.join(busy)}): stop it first, or make the image "
                           "elsewhere (--cache-root)")


def run_init(
    target: TargetSpec,
    opt_dir: Optional[str] = None,
    etc_dir: Optional[str] = None,
    qnx_tools: Optional[str] = None,
    cache_root: str = paths.CACHE_ROOT,
    minimal_opt: bool = False,
    full_opt: bool = False,
    skip_prefixes: Optional[Iterable[str]] = None,
    rebuild_qcow2: bool = True,
    quiet: bool = False,
    psdzdata: Optional[str] = None,
) -> str:
    """What is not given comes from `nbt-sim setup`'s folders (paths.py)."""
    cache = target_cache_dir(target, cache_root)
    refuse_in_use(cache)
    if target.os == "linux":
        data = psdzdata or paths.setting("psdzdata")
        swe = os.path.join(data, "swe") if data and os.path.isdir(os.path.join(data, "swe")) else data
        entrynav2.init(target, cache, swe, rebuild_qcow2, quiet=quiet)
        paths.stamp_image(cache)
        return cache
    os.makedirs(cache, exist_ok=True)
    qnx_tools = qnx_tools or paths.setting("qnx") or ""
    firmware = paths.setting("firmware")
    if target.id == "evo" and firmware:
        opt_dir = opt_dir or os.path.join(firmware, "opt")
        # Without it iDrive does not run; the minimal image has no iDrive.
        etc_dir = etc_dir or (None if minimal_opt else os.path.join(firmware, "etc"))
    elif target.id == "nbt":
        opt_dir = opt_dir or paths.setting("nbt")
    if opt_dir is None and target.opt_required and rebuild_qcow2:
        raise RuntimeError("the unit's /opt is needed: --opt <folder>, or ./setup.sh --firmware <folder>")
    keys_dir = os.path.join(cache, "ssh_keys")
    _generate_ssh_host_keys(keys_dir)

    ifs_dir = os.path.join(cache, "fat")
    os.makedirs(ifs_dir, exist_ok=True)
    build_ifs(target, qnx_tools, os.path.join(ifs_dir, "ifs.bin"), keys_dir, autostart_ssh=True, boot_mode="normal", quiet=quiet)
    build_ifs(target, qnx_tools, os.path.join(cache, "ifs-no-ssh.bin"), keys_dir, autostart_ssh=False, boot_mode="normal", quiet=quiet)
    prov_ifs = os.path.join(cache, "ifs-provision.bin")
    build_ifs(target, qnx_tools, prov_ifs, keys_dir, autostart_ssh=False, boot_mode="provision", quiet=quiet)

    uboot_env = os.path.join(cache, "uboot-env.bin")
    uboot_bin = os.path.join(cache, "u-boot.bin")
    if target.uses_uboot:
        write_pflash_env(uboot_env)
        shutil.copy2(os.path.join(REPO_ROOT, "build", target.id, "u-boot.bin"), uboot_bin)

    base_qcow2 = os.path.join(cache, "base.qcow2")
    if rebuild_qcow2 or not os.path.exists(base_qcow2):
        skips = () if full_opt else (skip_prefixes if skip_prefixes is not None else target.default_skip_opt_prefixes)
        build_base_qcow2(
            target=target,
            uboot_bin=uboot_bin,
            uboot_env=uboot_env,
            provision_ifs=prov_ifs,
            opt_src_dir=opt_dir,
            etc_src_dir=etc_dir,
            out_qcow2=base_qcow2,
            skip_prefixes=skips,
            minimal_opt=minimal_opt,
        )
        if target.id == "nbt":
            note = os.path.join(cache, "with_idrive")
            if opt_dir and paths.has_idrive(opt_dir) and not minimal_opt:
                with open(note, "w", encoding="utf-8"):
                    pass
            elif os.path.exists(note):
                os.remove(note)

    paths.stamp_image(cache)
    return cache
