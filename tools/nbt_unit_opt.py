#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The original NBT's /opt files the simulator uses, out of BMW's flash data (PSdZData).

    tools/nbt_unit_opt.py <psdzdata>/swe <out>        then: nbt-sim init --target nbt --opt <out>

The MOST service's stand-in (sim-most) speaks through the unit's own DSI library and
servicebroker, which this repository does not hold. They are in two of the unit's
packages: the boot loader package (btld_00001275: servicebroker, its configuration, the
servicebroker client library) and the system package (swfl_00001e6b: the DSI library).
The newest version of each is read.

A package is a stream of records: a header record (type 2: u16 index, u32 length, u16,
then "TargetPath=...;Name=...;..." text) followed by the file's data records (type 4,
same index). Files land under <out> by their path below the unit's /opt.
"""
from __future__ import annotations

import argparse
import mmap
import os
import struct
import sys

# (package, file name) for each file, in the unit's /opt.
FILES = (
    ("btld/btld_00001275", "servicebroker"),
    ("btld/btld_00001275", "servicebroker.cfg"),
    ("btld/btld_00001275", "libsys_dsi_servicebroker.so.2"),
    ("swfl/swfl_00001e6b", "libsys_dsi_base.so.2"),
)
OPT_PREFIX = "/fs/sda0/repository/istep/opt/"


def newest(swe: str, package: str) -> str:
    folder, stem = os.path.split(os.path.join(swe, package))
    if not os.path.isdir(folder):
        raise SystemExit(f"no {folder}: give the PSdZData 'swe' folder")
    versions = [n for n in os.listdir(folder) if n.startswith(stem + ".bin.")]
    if not versions:
        raise SystemExit(f"no {stem}.bin.* in {folder}")

    def key(name: str) -> tuple[int, ...]:
        return tuple(int(p) for p in name.rsplit(".", 1)[1].split("_") if p.isdigit())

    return os.path.join(folder, max(versions, key=key))


def extract(package: str, name: str) -> tuple[str, bytes]:
    """The file's target path and data, from the first header that names it."""
    with open(package, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
        at = m.find(b";Name=" + name.encode() + b";")
        if at < 0:
            raise SystemExit(f"{name} is not in {package}")
        text = m.rfind(b"TargetPath=", max(0, at - 512), at)
        if text < 9 or m[text - 9] != 0x02:
            raise SystemExit(f"{name}: no record header in {package}")
        index, length = struct.unpack_from("<HI", m, text - 8)
        fields = dict(kv.split("=", 1) for kv in m[text : text + length].decode("latin1").split(";") if "=" in kv)
        data = bytearray()
        q = text + length
        while q + 9 <= len(m) and m[q] == 0x04 and struct.unpack_from("<H", m, q + 1)[0] == index:
            size = struct.unpack_from("<I", m, q + 3)[0]
            data += m[q + 9 : q + 9 + size]
            q += 9 + size
        return fields.get("TargetPath", ""), bytes(data)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("swe", help="PSdZData's swe folder (holds btld/ and swfl/)")
    ap.add_argument("out", help="the /opt folder to write")
    args = ap.parse_args()
    for package, name in FILES:
        source = newest(args.swe, package)
        target, data = extract(source, name)
        if not target.startswith(OPT_PREFIX) or not data:
            raise SystemExit(f"{name}: unexpected place {target!r} in {source}")
        dest = os.path.join(args.out, target[len(OPT_PREFIX) :], name)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(data)
        os.chmod(dest, 0o755 if "/bin/" in target else 0o644)
        print(f"{os.path.relpath(dest, args.out)}  {len(data)} bytes  ({os.path.basename(source)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
