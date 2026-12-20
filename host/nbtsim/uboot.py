# SPDX-License-Identifier: MPL-2.0
"""Generate legacy U-Boot boot.scr.uimg script images (IH_TYPE_SCRIPT)."""
from __future__ import annotations

import struct
import zlib

IH_MAGIC = 0x27051956
IH_OS_LINUX = 5
IH_ARCH_ARM = 2
IH_TYPE_SCRIPT = 6
IH_COMP_NONE = 0

DEFAULT_EVO_SCRIPT = (
    "pci enum\n"
    "virtio scan\n"
    "fatload virtio 0:1 0x40200000 ifs.bin\n"
    "go 0x40200000\n"
)


def build_boot_scr_uimg(script: str = DEFAULT_EVO_SCRIPT, name: str = "nbt-sim") -> bytes:
    """Build a U-Boot legacy script image (64-byte header + length-prefixed script)."""
    script_bytes = script.encode("ascii")
    # U-Boot script payload format: array of big-endian uint32 lengths terminated by 0.
    payload = struct.pack(">II", len(script_bytes), 0) + script_bytes
    dcrc = zlib.crc32(payload) & 0xFFFFFFFF
    name_bytes = name.encode("ascii")[:32].ljust(32, b"\x00")

    hdr_no_hcrc = struct.pack(
        ">IIIIIII4B32s",
        IH_MAGIC,
        0,  # ih_hcrc filled below
        0,  # ih_time (deterministic)
        len(payload),
        0,  # ih_load
        0,  # ih_ep
        dcrc,
        IH_OS_LINUX,
        IH_ARCH_ARM,
        IH_TYPE_SCRIPT,
        IH_COMP_NONE,
        name_bytes,
    )
    hcrc = zlib.crc32(hdr_no_hcrc) & 0xFFFFFFFF
    header = struct.pack(
        ">IIIIIII4B32s",
        IH_MAGIC,
        hcrc,
        0,
        len(payload),
        0,
        0,
        dcrc,
        IH_OS_LINUX,
        IH_ARCH_ARM,
        IH_TYPE_SCRIPT,
        IH_COMP_NONE,
        name_bytes,
    )
    return header + payload


def write_boot_scr_uimg(path: str, script: str = DEFAULT_EVO_SCRIPT, name: str = "nbt-sim") -> None:
    with open(path, "wb") as f:
        f.write(build_boot_scr_uimg(script=script, name=name))


DEFAULT_EVO_BOOTCMD = "pci enum; virtio scan; fatload virtio 0:1 0x40200000 ifs.bin; go 0x40200000"
UBOOT_ENV_SIZE = 0x40000         # 256 KiB (U-Boot 2019.07 qemu_arm_defconfig)
UBOOT_PFLASH_SIZE = 64 * 1024 * 1024  # 64 MiB NOR flash bank 1 on QEMU virt


def build_uboot_env_sector(
    bootcmd: str = DEFAULT_EVO_BOOTCMD,
    bootdelay: int = 0,
    extra_vars: dict[str, str] | None = None,
    env_size: int = UBOOT_ENV_SIZE,
) -> bytes:
    """Build a standard U-Boot CRC32-prefixed environment block."""
    items = [f"bootdelay={bootdelay}", f"bootcmd={bootcmd}"]
    if extra_vars:
        for k, v in extra_vars.items():
            items.append(f"{k}={v}")
    body = ("\x00".join(items) + "\x00\x00").encode("ascii")
    if len(body) > env_size - 4:
        raise ValueError(f"U-Boot environment exceeds {env_size - 4} bytes")
    data = body.ljust(env_size - 4, b"\x00")
    crc = zlib.crc32(data) & 0xFFFFFFFF
    return struct.pack("<I", crc) + data


def write_pflash_env(
    path: str,
    bootcmd: str = DEFAULT_EVO_BOOTCMD,
    bootdelay: int = 0,
    extra_vars: dict[str, str] | None = None,
    pflash_size: int = UBOOT_PFLASH_SIZE,
) -> None:
    """Write a sparse 64 MiB pflash1 image containing the U-Boot environment."""
    sector = build_uboot_env_sector(bootcmd=bootcmd, bootdelay=bootdelay, extra_vars=extra_vars)
    with open(path, "wb") as f:
        f.write(sector)
        f.truncate(pflash_size)
