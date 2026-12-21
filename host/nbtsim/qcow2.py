# SPDX-License-Identifier: MPL-2.0
"""MBR-partitioned real QNX 6.5 QCOW2 builder and CoW overlay manager.

QNX 6.5 SP1's Linux host `mkxfs` omits qnx6 output support, so golden base
images are formatted and populated natively inside a brief QEMU QNX pass
using stock `mkqnx6fs` and `/usr/bin/tar` over a read-only USB staging disk.
Shared by both `evo` (ARMv7) and future `nbt` (x86) targets.
"""
from __future__ import annotations

import io
import math
import os
import select
import shutil
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence, Tuple

from .targets.base import TargetSpec

# NBT Evo's /opt layout, the default (targets/base.py; other units pass their own).
EVO_LAYOUT_DIRS = ("hmi/ID5/data/ro/Plugins", "sys/etc")
EVO_LAYOUT_LINKS = (("hmi/bin", "ID5/bin"), ("hmi/data", "ID5/data"), ("hmi/lib", "ID5/lib"))
EVO_MINIMAL_PREFIXES = (
    "sys/",
    "hmi/otf/",
    "hmi/ID5/lib/",
    "hmi/ID5/data/ro/Plugins/",
    "hmi/ID5/data/ro/PluginsCoded/",
    "conn/bin/",
)

SECTOR_SIZE = 512
ALIGN_SECTORS = 2048  # 1 MiB alignment


@dataclass(frozen=True)
class PartitionSpec:
    mbr_type: int
    start_sector: int
    size_sectors: int


def _normalize_tar_info(ti: tarfile.TarInfo, is_dir: bool = False, is_exec: bool = False) -> tarfile.TarInfo:
    ti.uid = 0
    ti.gid = 0
    ti.uname = "root"
    ti.gname = "root"
    ti.mtime = 0
    if is_dir:
        ti.type = tarfile.DIRTYPE
        ti.mode = 0o755
    elif ti.issym():
        ti.mode = 0o777
    else:
        ti.mode = 0o755 if is_exec else 0o644
    return ti


def _add_dir_entry(tf: tarfile.TarFile, arcname: str, seen_dirs: set[str]) -> None:
    if not arcname or arcname in seen_dirs:
        return
    parent = os.path.dirname(arcname)
    if parent:
        _add_dir_entry(tf, parent, seen_dirs)
    ti = _normalize_tar_info(tarfile.TarInfo(name=arcname), is_dir=True)
    tf.addfile(ti)
    seen_dirs.add(arcname)


def _add_symlink_entry(tf: tarfile.TarFile, arcname: str, linktarget: str, seen_dirs: set[str]) -> None:
    parent = os.path.dirname(arcname)
    if parent:
        _add_dir_entry(tf, parent, seen_dirs)
    ti = tarfile.TarInfo(name=arcname)
    ti.type = tarfile.SYMTYPE
    ti.linkname = linktarget
    _normalize_tar_info(ti)
    tf.addfile(ti)


def _add_text_entry(tf: tarfile.TarFile, arcname: str, text: str, seen_dirs: set[str]) -> None:
    parent = os.path.dirname(arcname)
    if parent:
        _add_dir_entry(tf, parent, seen_dirs)
    data = text.encode("utf-8")
    ti = _normalize_tar_info(tarfile.TarInfo(name=arcname))
    ti.size = len(data)
    tf.addfile(ti, io.BytesIO(data))


def build_opt_tar(
    opt_src_dir: Optional[str],
    out_tar: str,
    skip_prefixes: Sequence[str] = (),
    minimal: bool = False,
    layout_dirs: Sequence[str] = EVO_LAYOUT_DIRS,
    layout_links: Sequence[Tuple[str, str]] = EVO_LAYOUT_LINKS,
    minimal_prefixes: Sequence[str] = EVO_MINIMAL_PREFIXES,
    firmware_version: str = "",
    etc_src_dir: Optional[str] = None,
) -> int:
    """Create a deterministic root-owned ustar archive of trimmed /opt for QNX extraction.

    `etc_src_dir`: the unit's /etc, stored as unit-etc/ beside opt/ (the boot script
    links each entry the simulator has none of into /etc), less ETC_SKIP.

    Without `opt_src_dir`, only the layout: its folders, links and, with
    `firmware_version`, opt/sys/etc/nbt_version.txt (also added when a dump
    has none).
    """
    opt_src = os.path.abspath(opt_src_dir) if opt_src_dir else None
    if opt_src is not None and not os.path.isdir(opt_src):
        raise FileNotFoundError(f"--opt directory does not exist: {opt_src}")

    seen_dirs: set[str] = set()
    seen_links: set[str] = set()
    with tarfile.open(out_tar, mode="w", format=tarfile.USTAR_FORMAT) as tf:
        _add_dir_entry(tf, "opt", seen_dirs)

        seen_files: set[str] = set()
        for root, dirs, files in os.walk(opt_src, followlinks=False) if opt_src else ():
            rel_root = os.path.relpath(root, opt_src)
            if rel_root == ".":
                rel_root = ""
            dirs.sort()
            files.sort()

            pruned_dirs = []
            for d in dirs:
                rel_d = f"{rel_root}/{d}" if rel_root else d
                rel_d_slash = rel_d + "/"
                if any(rel_d_slash.startswith(p) for p in skip_prefixes):
                    continue
                if minimal and not any(
                    rel_d_slash.startswith(mp) or mp.startswith(rel_d_slash)
                    for mp in minimal_prefixes
                ):
                    continue
                pruned_dirs.append(d)
            dirs[:] = pruned_dirs

            if rel_root:
                _add_dir_entry(tf, f"opt/{rel_root}", seen_dirs)

            for name in files:
                rel_f = f"{rel_root}/{name}" if rel_root else name
                if any(rel_f.startswith(p) for p in skip_prefixes):
                    continue
                if minimal and not any(rel_f.startswith(mp) for mp in minimal_prefixes):
                    continue
                full = os.path.join(root, name)
                arcname = f"opt/{rel_f}"
                if os.path.islink(full):
                    target = os.readlink(full)
                    _add_symlink_entry(tf, arcname, target, seen_dirs)
                    seen_links.add(arcname)
                elif os.path.isfile(full):
                    st = os.lstat(full)
                    is_exec = bool(st.st_mode & 0o111)
                    ti = _normalize_tar_info(tarfile.TarInfo(name=arcname), is_exec=is_exec)
                    ti.size = st.st_size
                    with open(full, "rb") as src_f:
                        tf.addfile(ti, src_f)
                    seen_files.add(arcname)

        # Ensure critical car layout directories & symlinks exist.
        for rel in layout_dirs:
            _add_dir_entry(tf, f"opt/{rel}", seen_dirs)
        for rel, target in layout_links:
            name = f"opt/{rel}"
            if name not in seen_dirs and name not in seen_links:
                _add_symlink_entry(tf, name, target, seen_dirs)
        version_file = "opt/sys/etc/nbt_version.txt"
        if firmware_version and version_file not in seen_files and version_file not in seen_links:
            _add_text_entry(tf, version_file, firmware_version + "\n", seen_dirs)

        if etc_src_dir:
            _add_etc_entries(tf, os.path.abspath(etc_src_dir), seen_dirs)

    # Pad to a 1 MiB boundary with zero blocks for clean USB block-device reads.
    size = os.path.getsize(out_tar)
    padded = ((size + 65536 + (1024 * 1024 - 1)) // (1024 * 1024)) * (1024 * 1024)
    with open(out_tar, "ab") as f:
        f.truncate(padded)
    return padded


# The unit's accounts, keys and login setup never enter the simulator: it has its own.
ETC_SKIP = ("ssh", "passwd", "shadow", "group", "profile", "inetd.conf")
UNIT_ETC = "unit-etc"


def _add_etc_entries(tf: tarfile.TarFile, etc_src: str, seen_dirs: set[str]) -> None:
    if not os.path.isdir(etc_src):
        raise FileNotFoundError(f"--etc directory does not exist: {etc_src}")
    _add_dir_entry(tf, UNIT_ETC, seen_dirs)
    for root, dirs, files in os.walk(etc_src, followlinks=False):
        rel_root = os.path.relpath(root, etc_src)
        rel_root = "" if rel_root == "." else rel_root
        if not rel_root:
            dirs[:] = [d for d in dirs if d not in ETC_SKIP]
            files = [f for f in files if f not in ETC_SKIP]
        dirs.sort()
        if rel_root:
            _add_dir_entry(tf, f"{UNIT_ETC}/{rel_root}", seen_dirs)
        for name in sorted(files):
            full = os.path.join(root, name)
            arcname = f"{UNIT_ETC}/{rel_root}/{name}" if rel_root else f"{UNIT_ETC}/{name}"
            if os.path.islink(full):
                _add_symlink_entry(tf, arcname, os.readlink(full), seen_dirs)
            elif os.path.isfile(full):
                ti = _normalize_tar_info(tarfile.TarInfo(name=arcname), is_exec=bool(os.lstat(full).st_mode & 0o111))
                ti.size = os.path.getsize(full)
                with open(full, "rb") as src_f:
                    tf.addfile(ti, src_f)


def machine_args(target: TargetSpec) -> list[str]:
    """QEMU's machine, memory, CPU and accelerator for `target`."""
    cmd = [target.qemu_bin, "-M", target.qemu_machine]
    if target.use_kvm:
        # KVM when this user may use it; QEMU falls back to TCG if it fails to start.
        if os.access("/dev/kvm", os.R_OK | os.W_OK):
            cmd += ["-accel", "kvm"]
        cmd += ["-accel", "tcg"]
    else:
        # An emulated CPU is several times slower than the unit's, and software that
        # times the unit (NBT Manager waits 3 s for iDrive) would give up. With
        # -icount the guest's clock follows the instructions it runs while busy, and
        # the host's clock while idle. NBT_SIM_ICOUNT=off: the host's clock always.
        shift = os.environ.get("NBT_SIM_ICOUNT", target.icount_shift)
        if shift not in (None, "", "off"):
            cmd += ["-icount", f"shift={shift},align=off,sleep=on"]
    # The host's time of day in the RTC: the guest has no time zone, so it shows the
    # host's (iDrive's clock, the logs).
    cmd += ["-rtc", "base=localtime"]
    return cmd + ["-m", str(target.ram_mb), "-cpu", target.qemu_cpu, "-smp", str(target.smp)]


def boot_args(
    target: TargetSpec,
    qemu_dir: str,
    uboot_env: str,
    fat_dir: str,
    ifs: str,
    fat_writable: bool = False,
) -> list[str]:
    """How `target` reaches its boot image: U-Boot from a FAT folder, or -kernel (multiboot)."""
    if not target.uses_uboot:
        return ["-kernel", ifs]
    fat = f"file=fat:rw:{fat_dir},format=raw,media=disk" if fat_writable else (
        f"file=fat:{fat_dir},format=raw,media=disk,readonly=on"
    )
    return [
        "-bios",
        os.path.join(qemu_dir, "u-boot.bin"),
        "-drive",
        f"if=pflash,format=raw,unit=1,file={uboot_env},readonly=on",
        "-drive",
        fat,
    ]


def _create_mbr_raw(out_raw: str, parts: Sequence[PartitionSpec]) -> None:
    last_sector = max(p.start_sector + p.size_sectors for p in parts)
    total_sectors = last_sector + ALIGN_SECTORS
    with open(out_raw, "wb") as f:
        f.truncate(total_sectors * SECTOR_SIZE)

    sfdisk_lines = ["label: dos", "unit: sectors", ""]
    for p in parts:
        sfdisk_lines.append(f"start={p.start_sector}, size={p.size_sectors}, type={p.mbr_type:02x}")
    res = subprocess.run(
        ["sfdisk", out_raw],
        input="\n".join(sfdisk_lines) + "\n",
        text=True,
        capture_output=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"sfdisk failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")


def _run_qnx_provision(
    target: TargetSpec,
    qemu_dir: str,
    uboot_env: str,
    provision_ifs: str,
    raw_disk: str,
    opt_tar: str,
    timeout: float = 300.0,
    log_path: Optional[str] = None,
) -> None:
    with tempfile.TemporaryDirectory(prefix="nbt-sim-prov-fat-") as fat_dir:
        shutil.copy2(provision_ifs, os.path.join(fat_dir, "ifs.bin"))
        cmd = machine_args(target) + boot_args(
            target, qemu_dir, uboot_env, fat_dir, os.path.join(fat_dir, "ifs.bin"), fat_writable=True
        ) + [
            "-device",
            f"usb-ehci,id=ehci,addr={target.pci_addrs['usb_ehci']}",
            "-drive",
            f"file={raw_disk},format=raw,if=none,id=sda0",
            "-device",
            "usb-storage,bus=ehci.0,drive=sda0,port=1",
            "-drive",
            f"file={opt_tar},format=raw,if=none,id=opt_tar,snapshot=on",
            "-device",
            "usb-storage,bus=ehci.0,drive=opt_tar,port=2",
            "-display",
            "none",
            "-serial",
            "stdio",
            "-no-reboot",
        ]
        log_buf = bytearray()
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        ok = False
        failed = False
        deadline = time.monotonic() + timeout
        try:
            while time.monotonic() < deadline:
                rlist, _, _ = select.select([fd], [], [], 0.5)
                if rlist:
                    chunk = os.read(fd, 4096)
                    if not chunk:
                        break
                    log_buf.extend(chunk)
                    if b"@@NBT-SIM-PROVISION-OK@@" in log_buf:
                        ok = True
                        break
                    if b"@@NBT-SIM-PROVISION-FAIL@@" in log_buf:
                        failed = True
                        break
                    if b"(ksh) exited" in log_buf:
                        failed = True
                        break
                elif proc.poll() is not None:
                    break
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)

        if log_path:
            with open(log_path, "wb") as f:
                f.write(bytes(log_buf))
        if not ok or failed:
            tail = log_buf[-8192:].decode("utf-8", errors="replace").replace("\r", "")
            where = f" (whole console: {log_path})" if log_path else ""
            raise RuntimeError(f"QNX disk provisioning failed (ok={ok}, failed={failed}){where}:\n{tail}")


def build_base_qcow2(
    target: TargetSpec,
    qemu_dir: str,
    uboot_env: str,
    provision_ifs: str,
    opt_src_dir: Optional[str],
    out_qcow2: str,
    skip_prefixes: Optional[Iterable[str]] = None,
    minimal_opt: bool = False,
    etc_src_dir: Optional[str] = None,
    sda0_free_mb: int = 128,
    sda1_size_mb: Optional[int] = None,
) -> None:
    """Build golden MBR-partitioned base.qcow2 (sda0t179 RO + sda0t178 RW)."""
    skips = tuple(skip_prefixes) if skip_prefixes is not None else target.default_skip_opt_prefixes
    sda1_mb = sda1_size_mb if sda1_size_mb is not None else target.sda1_size_mb
    os.makedirs(os.path.dirname(os.path.abspath(out_qcow2)), exist_ok=True)

    # Beside the result, not in the system's temporary folder: a whole /opt is gigabytes,
    # and a full or quota-limited tmpfs shows up in the guest as disk write errors.
    out_dir = os.path.dirname(os.path.abspath(out_qcow2))
    with tempfile.TemporaryDirectory(prefix=".build-", dir=out_dir) as tmp:
        opt_tar = os.path.join(tmp, "opt.tar")
        raw = os.path.join(tmp, "disk.raw")

        tar_size = build_opt_tar(
            opt_src_dir,
            opt_tar,
            skip_prefixes=skips,
            minimal=minimal_opt,
            layout_dirs=target.opt_layout_dirs,
            layout_links=target.opt_layout_links,
            minimal_prefixes=target.opt_minimal_prefixes,
            firmware_version=target.firmware_version,
            etc_src_dir=etc_src_dir,
        )
        sda0_mb = max(192, math.ceil((tar_size / (1024 * 1024)) * 1.45) + sda0_free_mb)
        s0_sectors = (sda0_mb * 1024 * 1024) // SECTOR_SIZE
        s1_sectors = (sda1_mb * 1024 * 1024) // SECTOR_SIZE

        parts = [
            PartitionSpec(target.sda0_mbr_type, ALIGN_SECTORS, s0_sectors),
            PartitionSpec(target.sda1_mbr_type, ALIGN_SECTORS + s0_sectors, s1_sectors),
        ]
        _create_mbr_raw(raw, parts)

        _run_qnx_provision(
            target=target,
            qemu_dir=qemu_dir,
            uboot_env=uboot_env,
            provision_ifs=provision_ifs,
            raw_disk=raw,
            opt_tar=opt_tar,
            # The emulated unit writes some 10 MB/s; small disks get the fixed part.
            timeout=180.0 + tar_size / (1024 * 1024) / 4.0,
            log_path=os.path.join(out_dir, "provision.log"),
        )

        res = subprocess.run(
            ["qemu-img", "convert", "-f", "raw", "-O", "qcow2", "-c", raw, out_qcow2],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"qemu-img convert failed:\n{res.stdout}\n{res.stderr}")


def create_cow_overlay(base_qcow2: str, overlay_qcow2: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(overlay_qcow2)), exist_ok=True)
    if os.path.exists(overlay_qcow2):
        os.unlink(overlay_qcow2)
    res = subprocess.run(
        [
            "qemu-img",
            "create",
            "-f",
            "qcow2",
            "-b",
            os.path.abspath(base_qcow2),
            "-F",
            "qcow2",
            overlay_qcow2,
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"qemu-img create overlay failed:\n{res.stdout}\n{res.stderr}")
