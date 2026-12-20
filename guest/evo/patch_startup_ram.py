#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Patch the hardcoded 256 MB RAM size inside QNX QEMU virt startup-virt.

Verified disassembly of init_raminfo() in startup-virt (ARMv7 LE relocatable ELF):
    +0: e3a01201   mov r1, #0x10000000   ; 256 MB
    +4: e3a00101   mov r0, #0x40000000   ; RAM base
    +8: eafffffe   b   add_ram           ; R_ARM_JUMP24 add_ram

We verify the exact instruction sequence and update only the mov r1 immediate
to the requested multiple of 256 MB (valid ARM rotated immediate: 0x10000000..0x70000000).
"""
from __future__ import annotations

import argparse
import re
import struct
import subprocess
import sys


def encode_arm_mov_r1_256mb(ram_bytes: int) -> int:
    if ram_bytes <= 0 or (ram_bytes % 0x10000000) != 0 or ram_bytes > 0x70000000:
        raise ValueError(
            f"ram_bytes must be a multiple of 256 MiB in [256 MiB, 1792 MiB], got {ram_bytes:#x}"
        )
    imm8 = ram_bytes >> 28  # 1..7, rotate_imm = 2 (ROR 4: 0x0000000N ROR 4 = 0xN0000000)
    return 0xE3A01200 | imm8


def find_init_raminfo_file_offset(elf_path: str, readelf: str, objdump: str) -> int:
    secs = subprocess.check_output([readelf, "-SW", elf_path], text=True)
    text_offset = None
    for line in secs.splitlines():
        m = re.search(r"\s\.text\s+PROGBITS\s+([0-9a-fA-F]+)\s+([0-9a-fA-F]+)\s+", line)
        if m:
            text_offset = int(m.group(2), 16)
            break
    if text_offset is None:
        raise RuntimeError("Could not locate .text file offset in startup-virt")

    dis = subprocess.check_output([objdump, "-d", elf_path], text=True)
    m = re.search(r"^([0-9a-fA-F]+)\s+<init_raminfo>:\s*$", dis, re.MULTILINE)
    if not m:
        raise RuntimeError("Could not locate init_raminfo symbol in startup-virt")
    return text_offset + int(m.group(1), 16)


def patch_startup_ram(src: str, dst: str, ram_bytes: int, readelf: str, objdump: str) -> None:
    new_insn = encode_arm_mov_r1_256mb(ram_bytes)
    off = find_init_raminfo_file_offset(src, readelf, objdump)
    data = bytearray(open(src, "rb").read())
    i0, i1, i2 = struct.unpack_from("<III", data, off)
    if (i0, i1, i2) != (0xE3A01201, 0xE3A00101, 0xEAFFFFFE):
        raise RuntimeError(
            f"Unexpected init_raminfo instructions at file offset {off:#x}: "
            f"{i0:#010x} {i1:#010x} {i2:#010x}"
        )
    struct.pack_into("<I", data, off, new_insn)
    with open(dst, "wb") as f:
        f.write(data)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--dst", required=True)
    ap.add_argument("--ram-bytes", required=True, type=lambda s: int(s, 0))
    ap.add_argument("--readelf", required=True)
    ap.add_argument("--objdump", required=True)
    args = ap.parse_args()
    patch_startup_ram(args.src, args.dst, args.ram_bytes, args.readelf, args.objdump)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
