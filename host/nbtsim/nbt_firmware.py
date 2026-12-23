# SPDX-License-Identifier: MPL-2.0
"""NBT's /opt files the simulator uses, out of BMW's flash data (PSdZData): the MOST service's
libraries, and iDrive with all it reads.

    PYTHONPATH=host python3 -m nbtsim.nbt_firmware <psdzdata>/swe <out> [--version V]
    then: nbt-sim init --target nbt --opt <out>

A package is a stream of records: u8 type, u16 index, u32 length, u16, then the bytes. Type 2 is
a header, "TargetPath=...;Name=...;..." text; the type 4 records after it with its index are the
file's data, added to what an earlier header of the same path began when it says Append=On. The
newest version is taken unless --version names one (003_013). What it writes stays on this PC.

iDrive's program is "zipped", as the unit's loader reads it: 32 bytes with the size at 28, then
blocks of u32 size, u32 packed size (big endian) and LZO1X data, a size of 0 at the end.
"""
from __future__ import annotations

import argparse
import mmap
import os
import shutil
import struct
import sys
from concurrent.futures import ProcessPoolExecutor
from typing import Iterator, NamedTuple, Optional

# Boot loader (servicebroker, the settings' libraries), system, iDrive, its pictures of the cars.
PACKAGES = (("btld", "00001275"), ("swfl", "00001e6b"), ("swfl", "000021d2"), ("swfl", "00001280"))
IDRIVE = "000021d2"
ROOT = "/fs/sda0/repository/istep/"
# In the unit's own system, not in /opt: what the programs of /opt/hmi link.
SYSTEM_LIBRARIES = ("libnvgpu.so", "libnvrmsys.so", "libnvsys.so", "libnvblt.so", "libheartbeat.so.3",
                    "libbacktrace.so.1", "libcpp-ne.so.4", "libsocket.so.3")
PROGRAM, ZIPPED = "hmi/bin/HmiMain3D", "hmi/bin/zipped/HmiMain3D"
NEEDED = (PROGRAM, "sys/bin/servicebroker", "sys/lib/libsys_dsi_base.so.2", "sys/lib/libsys_dsi_servicebroker.so.2",
          "sys/lib/libsys_data_prj_nbt_systemsettings_srvconf.so")
ZIP_MAGIC = bytes.fromhex("00e94c5a4fff1aac")


class FirmwareError(RuntimeError):
    pass


class Piece(NamedTuple):
    package: str
    start: int
    size: int


def place(path: str) -> Optional[str]:
    """Where the unit's file goes below /opt; None: not taken."""
    if path.startswith(ROOT + "opt/"):
        name = path[len(ROOT) + 4:]
        if name.startswith(("hmi/", "sys/etc/", "sys/lib/")) or name == "sys/bin/servicebroker":
            return name
    folder, name = os.path.split(path)
    return f"sys/lib/{name}" if folder == ROOT + "lib" and name in SYSTEM_LIBRARIES else None


def package_file(swe: str, kind: str, number: str, version: str = "") -> str:
    """The package's newest file (of a version, "003_013")."""
    folder, stem = os.path.join(swe, kind), f"{kind}_{number}.bin."
    names = [n for n in os.listdir(folder) if n.startswith(stem + version)] if os.path.isdir(folder) else []
    if not names:
        raise FirmwareError(f"no {stem}{version or '*'} in {folder}: it takes the 'swe' folder of BMW's flash data (PSdZData)")
    return os.path.join(folder, max(names, key=lambda n: tuple(int(p) for p in n[len(stem):].split("_") if p.isdigit())))


def files(package: str, data: mmap.mmap) -> Iterator[tuple[str, bool, list[Piece]]]:
    """The package's files: path, whether it continues an earlier one, where its data is."""
    at, path, more, index, pieces = 0, "", False, -1, []  # type: int, str, bool, int, list[Piece]
    while at + 9 <= len(data):
        kind = data[at]
        number, size = struct.unpack_from("<HI", data, at + 1)
        start = at + 9
        at = start + size
        if at > len(data):
            raise FirmwareError(f"{package}: cut short")
        if kind == 2:
            if path:
                yield path, more, pieces
            fields = dict(kv.split("=", 1) for kv in data[start:at].decode("latin1").split(";") if "=" in kv)
            folder, name = fields.get("TargetPath", ""), fields.get("Name", "")
            path = os.path.normpath(os.path.join(folder, name)) if folder and name else ""
            more, index, pieces = fields.get("Append") == "On", number, []
        elif kind == 4 and number == index:
            pieces.append(Piece(package, start, size))
    if path:
        yield path, more, pieces


def unlzo(block: tuple[bytes, int]) -> bytes:
    """One block of LZO1X data (the format: Linux, Documentation/staging/lzo.rst)."""
    src, size = block
    out = bytearray()
    at = 0
    state = 0  # how many literals the last instruction copied; 4: a run of them
    if src[0] > 17:
        n = src[0] - 17
        out += src[1:1 + n]
        at, state = 1 + n, min(n, 4)

    def longer(n: int) -> int:
        nonlocal at
        while not src[at]:
            n += 255
            at += 1
        at += 1
        return n + src[at - 1]

    while True:
        t = src[at]
        at += 1
        if t >= 64:
            n = 5 + (t >> 5 & 3) if t >= 128 else 3 + (t >> 5 & 1)
            back = (src[at] << 3) + (t >> 2 & 7) + 1
            state = t & 3
            at += 1
        elif t >= 16:
            long = 31 if t >= 32 else 7
            n = 2 + (t & long or longer(long))
            back = src[at] >> 2 | src[at + 1] << 6
            state = src[at] & 3
            at += 2
            if t >= 32:
                back += 1
            else:
                back += 16384 + ((t & 8) << 11)
                if back == 16384:
                    break
        elif not state:
            n = 3 + (t or longer(15))
            out += src[at:at + n]
            at, state = at + n, 4
            continue
        else:
            n, back = (3, 2049) if state == 4 else (2, 1)
            back += (src[at] << 2) + (t >> 2)
            state = t & 3
            at += 1
        begin = len(out) - back
        if begin < 0:
            raise FirmwareError("a zipped program: a block refers to before its start")
        if back >= n:
            out += out[begin:begin + n]
        else:
            out += (out[begin:] * (n // back + 1))[:n]
        if state:
            out += src[at:at + state]
            at += state
    if len(out) != size:
        raise FirmwareError(f"a zipped program: a block of {len(out)} bytes, not {size}")
    return bytes(out)


def unzip(data: bytes) -> bytes:
    if data[:8] != ZIP_MAGIC:
        raise FirmwareError("a zipped program: another format")
    at, blocks = 32, []
    while True:
        size, = struct.unpack_from(">I", data, at)
        if not size:
            break
        packed, = struct.unpack_from(">I", data, at + 4)
        blocks.append((data[at + 8:at + 8 + packed], size))
        at += 8 + packed
    with ProcessPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        out = b"".join(pool.map(_block, blocks, chunksize=4))
    if len(out) != struct.unpack_from("<I", data, 28)[0]:
        raise FirmwareError("a zipped program: another size than it says")
    return out


def _block(block: tuple[bytes, int]) -> bytes:
    return block[0] if len(block[0]) >= block[1] else unlzo(block)


def extract(swe: str, out: str, version: str = "") -> str:
    """The files below `out`, which is made anew; the version."""
    package = package_file(swe, "swfl", IDRIVE, version)
    version = "_".join(package.split(".bin.")[1].split("_")[:2])
    maps: dict[str, mmap.mmap] = {}
    found: dict[str, list[Piece]] = {}
    for kind, number in PACKAGES:
        package = package_file(swe, kind, number, version)
        with open(package, "rb") as fh:
            maps[package] = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        for path, more, pieces in files(package, maps[package]):
            name = place(path)
            if name:
                found[name] = found.get(name, []) + pieces if more else pieces
    if ZIPPED in found:
        found[PROGRAM] = found.pop(ZIPPED)
    missing = [name for name in NEEDED if name not in found]
    if missing:
        raise FirmwareError(f"version {version}: no {', '.join(missing)}")
    new = out + ".new"
    shutil.rmtree(new, ignore_errors=True)
    for name, pieces in found.items():
        body = b"".join(maps[p.package][p.start:p.start + p.size] for p in pieces)
        if name == PROGRAM and body[:4] != b"\x7fELF":
            body = unzip(body)
        dest = os.path.join(new, name)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(body)
        os.chmod(dest, 0o755 if "/bin/" in name else 0o644)
    shutil.rmtree(out, ignore_errors=True)
    os.replace(new, out)
    return version


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("swe", help="PSdZData's swe folder (holds btld/ and swfl/)")
    ap.add_argument("out", help="the /opt folder to write (replaced)")
    ap.add_argument("--version", default="", help="for example 003_013 (default: the newest)")
    args = ap.parse_args()
    try:
        print(f"NBT {extract(args.swe, args.out, args.version)}: {args.out}")
    except (FirmwareError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
