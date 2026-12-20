# SPDX-License-Identifier: MPL-2.0
"""A multiboot header in front of a QNX x86 boot image.

QNX 6.5's x86 startup takes a multiboot entry (EAX 0x2badb002, the memory map
at EBX), but mkifs writes no multiboot header. With one in front, carrying
load addresses (flag 16), QEMU's -kernel copies the image to its address and
jumps to startup in 32-bit protected mode: no disk image, IPL or GRUB. The
startup header gives both addresses: startup_vaddr at 12, image_paddr at 20.
"""
from __future__ import annotations

import struct

MAGIC = 0x1BADB002
FLAGS = 0x00010002  # memory information wanted, load addresses given
HEADER_SIZE = 32


def wrap(ifs: bytes) -> bytes:
    if len(ifs) < 24:
        raise ValueError("boot image too short for a startup header")
    entry, = struct.unpack_from("<I", ifs, 12)
    paddr, = struct.unpack_from("<I", ifs, 20)
    load = paddr - HEADER_SIZE
    if load <= 0 or not entry:
        raise ValueError(f"boot image has no usable load address ({paddr:#x}) or entry ({entry:#x})")
    header = struct.pack(
        "<8I", MAGIC, FLAGS, (-(MAGIC + FLAGS)) & 0xFFFFFFFF, load, load, 0, 0, entry
    )
    return header + ifs


def wrap_file(path: str) -> None:
    with open(path, "rb") as f:
        data = f.read()
    with open(path, "wb") as f:
        f.write(wrap(data))
