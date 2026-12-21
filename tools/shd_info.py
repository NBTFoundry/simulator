#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The interface of the unit's binary shaders (PowerVR SGX, glShaderBinary 0x8C0A).

  shd_info.py index <folder>...     <hash> <stage> <path> for every binary below the folders
  shd_info.py show <file>...        hash and GLSL declarations of each binary's interface
  shd_info.py find <hash> <folder>  the files with that hash

<hash> is what guest/common/gles_shader_binary.c names a binary by (FNV-1a 64 of the file,
16 hex digits): a replacement for it is the file <hash>.glsl. Only the interface is read,
never the machine code. Reads a dump of the unit; writes nothing.
"""
from __future__ import annotations

import os
import struct
import sys

MAGIC = 0x38B4FA10
TYPES = {2: "float", 3: "vec2", 4: "vec3", 5: "vec4", 6: "int", 0x12: "mat3", 0x16: "mat4",
         0x18: "sampler2D", 0x1A: "samplerCube", 0x1E: "samplerExternalOES"}
QUALIFIERS = {3: "uniform", 4: "attribute", 5: "varying", 6: "varying", 7: "out"}
PRECISIONS = {0: "", 1: "lowp ", 2: "mediump ", 3: "highp "}


def fnv64(data: bytes) -> str:
    h = 0xCBF29CE484222325
    for b in data:
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return f"{h:016x}"


def parse(data: bytes):
    """(stage, [(name, builtin, type, qualifier, precision, array)]) or None."""
    n = len(data)
    if n < 0x48 or struct.unpack_from(">I", data, 0)[0] != MAGIC or struct.unpack_from(">I", data, 0x1C)[0] != n - 0x20:
        return None
    stage = struct.unpack_from(">I", data, 0x20)[0]
    if stage > 1:
        return None
    p = 0x44
    while p + 8 <= n and data[p + 4:p + 8] == b" PSU":      # the code: skipped
        p += 4 + struct.unpack_from(">I", data, p)[0]
    if p + 2 > n:
        return None
    p += 2 + 4 * struct.unpack_from(">H", data, p)[0]        # constants
    if p + 2 > n:
        return None
    count = struct.unpack_from(">H", data, p)[0]
    p += 2
    symbols = []
    for _ in range(count):
        end = data.find(b"\0", p)
        if end < 0 or end + 19 > n:
            return None
        builtin, typ, qualifier, precision, _flags, _active, declared = struct.unpack_from(">HBBBBHH", data, end + 1)
        symbols.append((data[p:end].decode("latin-1"), builtin, typ, qualifier, precision, declared))
        p = end + 19
    return ("fragment" if stage else "vertex", symbols) if p == n else None


def binaries(folders):
    for folder in folders:
        for root, _dirs, files in os.walk(folder):
            for name in sorted(files):
                if name.endswith(".shd"):
                    path = os.path.join(root, name)
                    with open(path, "rb") as fh:
                        yield path, fh.read()


def show(path: str, data: bytes) -> None:
    parsed = parse(data)
    if not parsed:
        print(f"{path}: not a binary this tool reads")
        return
    stage, symbols = parsed
    print(f"// {fnv64(data)} {stage} {path}")
    for name, builtin, typ, qualifier, precision, array in symbols:
        note = "  // built-in" if builtin or name.startswith("gl_") else ""
        size = f"[{array}]" if array else ""
        print(f"{QUALIFIERS.get(qualifier, f'qualifier{qualifier}')} {PRECISIONS.get(precision, '')}"
              f"{TYPES.get(typ, f'type{typ:#x}')} {name}{size};{note}")
    print()


def main() -> int:
    if len(sys.argv) < 3 or sys.argv[1] not in ("index", "show", "find"):
        sys.exit(__doc__)
    if sys.argv[1] == "index":
        for path, data in binaries(sys.argv[2:]):
            parsed = parse(data)
            print(fnv64(data), parsed[0] if parsed else "unreadable", path)
    elif sys.argv[1] == "show":
        for path in sys.argv[2:]:
            with open(path, "rb") as fh:
                show(path, fh.read())
    else:
        for path, data in binaries(sys.argv[3:]):
            if fnv64(data) == sys.argv[2].lower():
                print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
