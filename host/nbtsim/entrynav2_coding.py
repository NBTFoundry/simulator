# SPDX-License-Identifier: MPL-2.0
"""The EntryNav2's coding: what the car's maker set in the unit (display, language, equipment).

The unit keeps these 1489 bytes in its flash memory (guest/entrynav2/early/flash), where iDrive
reads them through the persistence library. Here the unit's own libraries say how:
libhwinfoperscustom where each block lies and the values of an uncoded unit, libhmicoding
which bits have which name. guest/entrynav2/coding.conf then sets a few by name.
"""
from __future__ import annotations

import struct
from typing import Iterable

HWINFO = "usr/local/lib/libhwinfoperscustom.so.7.0.0"
FEATURES = "opt/hmi/lib/libhmicoding.so"
FIRST_BLOCK = 0x3000
FEATURE_SIZE = 36  # file, name, block (16 bits), byte, mask and value (8 bits each), id, value's name, 2 unused


class _Elf:
    """A 32-bit little-endian library: its bytes by address, its exported symbols."""

    def __init__(self, data: bytes):
        self.data = data
        phoff, = struct.unpack_from("<I", data, 28)
        size, count = struct.unpack_from("<HH", data, 42)
        heads = [struct.unpack_from("<8I", data, phoff + i * size) for i in range(count)]
        self.loads = [(vaddr, offset, filesz) for kind, offset, vaddr, _, filesz, *_ in heads if kind == 1]
        dynamic = next((offset, filesz) for kind, offset, _, _, filesz, *_ in heads if kind == 2)
        self.dyn = dict(struct.iter_unpack("<II", data[dynamic[0]:sum(dynamic)]))

    def offset(self, vaddr: int) -> int:
        for start, offset, size in self.loads:
            if start <= vaddr < start + size:
                return vaddr - start + offset
        raise ValueError(f"no such address: {vaddr:#x}")

    def address(self, offset: int) -> int:
        for vaddr, start, size in self.loads:
            if start <= offset < start + size:
                return offset - start + vaddr
        raise ValueError(f"not loaded: {offset:#x}")

    def text(self, vaddr: int) -> str:
        at = self.offset(vaddr)
        return self.data[at:self.data.index(b"\0", at)].decode("latin-1")

    def symbol(self, name: str) -> bytes:
        symtab, strtab = self.offset(self.dyn[6]), self.dyn[5]
        for at in range(symtab, self.offset(strtab), 16):
            st_name, value, size = struct.unpack_from("<III", self.data, at)
            if value and size and self.text(strtab + st_name) == name:
                start = self.offset(value)
                return self.data[start:start + size]
        raise ValueError(f"no symbol {name}")


def read_tables(hwinfo: bytes, features: bytes) -> dict:
    """{"default": hex, "blocks": [offset], "features": {name: [block, byte, mask, {value name: value}]}}"""
    lib = _Elf(hwinfo)
    size, = struct.unpack("<H", lib.symbol("Coding_AreaSizeTable"))
    offsets = lib.symbol("Coding_BlockOffsetTable")
    blocks = list(struct.unpack(f"<{len(offsets) // 2}H", offsets))
    default = lib.symbol("Coding_CodingDataDefault")[:size]

    lib = _Elf(features)
    first = lib.address(lib.data.index(b"va_FIRST_ENTRY\0"))
    at = lib.data.index(struct.pack("<I", first)) - 24
    table: dict = {}
    while True:
        _, name, block, byte, bits, _, value, _, _ = struct.unpack_from("<9I", lib.data, at)
        at += FEATURE_SIZE
        value_name = lib.text(value)
        if value_name == "va_LAST_ENTRY":
            break
        key, index = lib.text(name), (block & 0xFFFF) - FIRST_BLOCK
        if not key or not 0 <= index < len(blocks):
            continue
        entry = table.setdefault(key, [index, byte, bits & 0xFF, {}])
        value_name = value_name.removeprefix("va_").removeprefix(key).lstrip("_") or "aktiv"
        if value_name != "VariantVal":
            entry[3][value_name] = bits >> 8 & 0xFF
    return {"default": default.hex(), "blocks": blocks, "features": table}


def read_conf(lines: Iterable[str]) -> dict[str, str]:
    fields = (line.split("#", 1)[0].split() for line in lines)
    return {f[0]: f[1] for f in fields if len(f) == 2}


def coding(tables: dict, settings: dict[str, str]) -> bytes:
    """The coding area with SETTINGS (name: value's name, or a number) over the unit's defaults."""
    area = bytearray.fromhex(tables["default"])
    for name, wanted in settings.items():
        if name not in tables["features"]:
            raise ValueError(f"coding: this firmware has no {name}")
        block, byte, mask, values = tables["features"][name]
        if wanted in values:
            value = values[wanted]
        elif wanted.isdecimal():
            value = int(wanted)
        else:
            raise ValueError(f"coding: {name} is one of {', '.join(values)}, not {wanted}")
        shift = (mask & -mask).bit_length() - 1
        if value << shift & ~mask:
            raise ValueError(f"coding: {name} cannot be {wanted}")
        at = tables["blocks"][block] + byte
        area[at] = area[at] & ~mask | value << shift
    return bytes(area)
