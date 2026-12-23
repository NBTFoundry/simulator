# SPDX-License-Identifier: MPL-2.0
"""The EntryNav2's disks and QEMU command (its other half: guest/entrynav2).

The unit runs Linux, so nothing here goes through QNX: its system comes out of BMW's flash
data (entrynav2_firmware.py) onto an ext4 disk, Linux 3.12.25, the unit's version, is built
for QEMU's "virt" board, and what the simulator adds is a third small disk, /nbt-sim.

  /dev/vda  system.qcow2   the unit's /, read-only as on the unit
  /dev/vdb  sim.img        /nbt-sim: init, services.conf, the stand-ins
  /dev/vdc  data.qcow2     /var/local

The window to the PC's compositor (ivshmem.bin of the other units) is the guest's last
32 MiB of memory: a memory node of its own, a shared file on the PC, kept from the kernel by
simshm= and mapped through /dev/mem in the guest.
"""
from __future__ import annotations

import io
import ipaddress
import json
import os
import shutil
import subprocess
import tarfile
from typing import Optional

from . import entrynav2_coding, paths
from .entrynav2_firmware import Firmware, newest_version
from .targets.base import TargetSpec

GUEST = os.path.join(paths.ROOT, "guest", "entrynav2")
RAM_BASE = 0x40000000  # QEMU's virt board
SIM_CARD = "52:54:00:4e:42:01"  # init's sim0
CAR_CARD = "52:54:00:4e:42:02"  # the unit's eth0
WIFI_CARD = "52:54:00:4e:42:03"  # its access point, wlan0
# The kernel's init=, on the unit's own disk: mounts /nbt-sim over itself and goes on there.
STUB = b"#!/bin/bash\n/bin/mount -t ext4 -o ro /dev/vdb /nbt-sim && exec /nbt-sim/init\n"
# What a 3.12 kernel knows of ext4.
EXT4 = ["-q", "-t", "ext4", "-O", "^metadata_csum,^64bit,^orphan_file,^metadata_csum_seed", "-E", "root_owner=0:0"]


def _mke2fs(tar: str, image: str, size_mb: int) -> None:
    if os.path.exists(image):
        os.unlink(image)
    tool = shutil.which("mke2fs", path=os.environ.get("PATH", "") + ":/usr/sbin:/sbin")
    res = subprocess.run([tool or "mke2fs", *EXT4, "-d", tar, image, f"{size_mb}M"], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"mke2fs could not make {image} (it takes e2fsprogs 1.47.1 or newer):\n{res.stderr}")


def _disk(tar: str, out: str, size_mb: int) -> None:
    raw = out + ".raw"
    _mke2fs(tar, raw, size_mb)
    subprocess.run(["qemu-img", "convert", "-f", "raw", "-O", "qcow2", raw, out], check=True)
    os.unlink(raw)


def _shadow(passwd: str, password: str) -> bytes:
    """Accounts without a password but root's: never the unit's own hash."""
    from .init_cmd import _des_crypt
    names = [line.split(":", 1)[0] for line in passwd.splitlines() if ":" in line]
    return "".join(f"{n}:{_des_crypt(password) if n == 'root' else '*'}:16000:0:99999:7:::\n" for n in names).encode()


def _coding(cache: str) -> bytes:
    with open(os.path.join(cache, "coding.json"), encoding="utf-8") as fh:
        tables = json.load(fh)
    with open(os.path.join(GUEST, "coding.conf"), encoding="utf-8") as fh:
        return entrynav2_coding.coding(tables, entrynav2_coding.read_conf(fh))


def _shaders() -> dict[str, str]:
    """GLSL for the unit's binary shaders: the NBT EVO's files, under this unit's hashes too."""
    evo = os.path.join(paths.ROOT, "guest", "evo", "hmi", "shaders")
    files = {name: os.path.join(evo, name) for name in sorted(os.listdir(evo)) if name.endswith(".glsl")}
    with open(os.path.join(GUEST, "shaders.map"), encoding="utf-8") as fh:
        rows = [line.split() for line in fh if line.strip() and not line.startswith("#")]
    return files | {f"{here}.glsl": files[f"{there}.glsl"] for here, there, _ in rows}


def build_sim_disk(target: TargetSpec, cache: str) -> None:
    """/nbt-sim: guest/entrynav2 and the Makefile's programs (build/entrynav2/root)."""
    tar_path = os.path.join(cache, "sim.tar")

    def plain(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        info.mode = 0o755 if info.isdir() or info.mode & 0o100 else 0o644
        return info

    with tarfile.open(tar_path, "w") as tar:
        for name in ("init", "services.conf", "compositor.conf", "vmostd.conf", "units", "bin", "early"):
            tar.add(os.path.join(GUEST, name), name, filter=plain)
        built = os.path.join(paths.ROOT, "build", target.id, "root")
        for name in sorted(os.listdir(built)) if os.path.isdir(built) else []:
            tar.add(os.path.join(built, name), name, filter=plain)
        folder = tarfile.TarInfo("shaders")
        folder.type, folder.mode = tarfile.DIRTYPE, 0o755
        tar.addfile(folder)
        for name, path in _shaders().items():
            tar.add(path, f"shaders/{name}", filter=plain)
        with open(os.path.join(cache, "passwd"), encoding="utf-8") as fh:
            shadow = _shadow(fh.read(), target.default_ssh_password)
        for name, body in ("shadow", shadow), ("coding.bin", _coding(cache)):
            info = tarfile.TarInfo(name)
            info.mode, info.size = 0o600, len(body)
            tar.addfile(info, io.BytesIO(body))
    _mke2fs(tar_path, os.path.join(cache, "sim.img"), os.path.getsize(tar_path) // 1048576 + 16)
    os.unlink(tar_path)


def init(target: TargetSpec, cache: str, swe: Optional[str], rebuild: bool, quiet: bool = False,
         version: Optional[str] = None) -> str:
    os.makedirs(cache, exist_ok=True)
    out = subprocess.DEVNULL if quiet else None
    subprocess.run(["make", "-C", paths.ROOT, "TARGET=entrynav2", f"DOWNLOADS={os.path.join(paths.CACHE_ROOT, 'dl')}",
                    "all"], check=True, stdout=out)
    shutil.copy2(os.path.join(paths.ROOT, "build", target.id, "zImage"), os.path.join(cache, "zImage"))
    system = os.path.join(cache, "system.qcow2")
    if rebuild or not os.path.exists(system):
        if not swe:
            raise RuntimeError("the unit's firmware is needed: --psdzdata <folder> with BMW's flash data (swe/)")
        firmware = Firmware(swe, version or newest_version(swe))
        with open(os.path.join(cache, "passwd"), "wb") as fh:
            fh.write(firmware.read("etc/passwd"))
        with open(os.path.join(cache, "coding.json"), "w", encoding="utf-8") as fh:
            json.dump(entrynav2_coding.read_tables(firmware.read(entrynav2_coding.HWINFO),
                                                   firmware.read(entrynav2_coding.FEATURES)), fh)
        tar = os.path.join(cache, "unit.tar")
        firmware.write_tar(tar, below="var/local/")
        _disk(tar, os.path.join(cache, "data.qcow2"), target.sda1_size_mb)
        firmware.write_tar(tar, extra={"nbt-sim/init": STUB})
        _disk(tar, system, os.path.getsize(tar) // 1048576 + 512)
        os.unlink(tar)
        with open(os.path.join(cache, "version"), "w", encoding="utf-8") as fh:
            fh.write(firmware.version + "\n")
    build_sim_disk(target, cache)
    return cache


def qemu_cmd(target: TargetSpec, cache: str, run_dir: str, ssh_port: int, qmp_sock: str, shm_path: str,
             phone_port: int = 0) -> list[str]:
    ram, shm = target.ram_mb, target.ivshmem_size_mb
    window = f"simshm={shm}M@{RAM_BASE + ram * 1048576:#x}"
    panel = "NBT_SIM_PANEL={}x{}".format(*target.panel)  # the kernel hands it to init
    cmd = [
        target.qemu_bin, "-M", target.qemu_machine, "-cpu", target.qemu_cpu, "-smp", str(target.smp),
        "-accel", "tcg,thread=multi", "-m", str(ram + shm),
        "-object", f"memory-backend-ram,id=ram,size={ram}M",
        "-object", f"memory-backend-file,id=shm,mem-path={shm_path},size={shm}M,share=on",
        "-numa", f"node,cpus=0-{target.smp - 1},memdev=ram", "-numa", "node,memdev=shm",
        "-kernel", os.path.join(cache, "zImage"),
        "-append", f"root=/dev/vda ro rootfstype=ext4 console=ttyAMA0 loglevel=4 panic=5 init=/nbt-sim/init {window} {panel}",
        "-display", "none", "-serial", "stdio", "-qmp", f"unix:{qmp_sock},server=on,wait=off",
        "-device", "virtio-rng-device",
        "-rtc", "base=localtime",  # iDrive shows the time of day, and the unit has no time zone
    ]
    drives = [
        ("system", f"file={os.path.join(run_dir, 'overlay.qcow2')},format=qcow2"),
        ("sim", f"file={os.path.join(cache, 'sim.img')},format=raw,readonly=on"),
        ("data", f"file={os.path.join(run_dir, 'data.qcow2')},format=qcow2"),
    ]
    # The board gives the first -device the highest address: vda is the last one.
    for name, what in reversed(drives):
        cmd += ["-drive", f"if=none,id={name},{what}", "-device", f"virtio-blk-device,drive={name}"]
    cmd += [
        "-netdev", "user,id=car,net=169.254.0.0/16,restrict=on",
        "-device", f"virtio-net-device,netdev=car,mac={CAR_CARD}",
        "-netdev", f"user,id=sim,net=10.0.2.0/24,hostfwd=tcp:{target.default_ssh_host}:{ssh_port}-10.0.2.15:22",
        "-device", f"virtio-net-device,netdev=sim,mac={SIM_CARD}",
    ]
    if target.phone_ip and phone_port:
        net = ipaddress.ip_interface(f"{target.phone_ip}/{target.phone_prefix}").network
        cmd += [
            "-netdev", f"user,id=wifi,net={net},host={net[2]},dns={net[3]},dhcpstart={net[4]},restrict=on,"
                       f"hostfwd=tcp:{target.default_ssh_host}:{phone_port}-{target.phone_ip}:8080",
            "-device", f"virtio-net-device,netdev=wifi,mac={WIFI_CARD}",
        ]
    return cmd + target.extra_qemu_args
