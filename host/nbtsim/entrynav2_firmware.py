# SPDX-License-Identifier: MPL-2.0
"""The EntryNav2's system out of BMW's flash data (PSdZData), as a tar file.

    python3 -m nbtsim.entrynav2_firmware <psdzdata>/swe <out.tar> [--version V] [--brand bmw|mini]
    python3 -m nbtsim.entrynav2_firmware <psdzdata>/swe --list [REGEX]

A package holds one record per path: a `struct stat` (its mode 28, owner 20 and size 12
bytes before the path), the path under /tmp/rootfs, a NUL, then the content, stored or as
one zlib stream. A file over 50 MiB is several records of the same path, in order. The
newest version is taken unless --version names one (002_174). `nbt-sim init --target
entrynav2` makes the unit's disk of it; what it writes stays on this PC.
"""
from __future__ import annotations

import argparse
import io
import mmap
import os
import re
import stat
import struct
import sys
import tarfile
import zlib
from typing import Iterator, NamedTuple, Optional

# Base system, system, browser and media, pictures (BMW, MINI), what every brand draws with
# (templates, fonts, shaders), the cars' pictures, iDrive's programs. A later package's file
# replaces an earlier one's.
PACKAGES = (("btld", "000034ac"), ("swfl", "00003bb8"), ("swfl", "00003bbc"),
            ("swfl", "00003bbd"), ("swfl", "00003bbe"), ("swfl", "00003bc0"),
            ("swfl", "00003bc2"), ("swfl", "00003bbf"))
PICTURES = {"bmw": "00003bbd", "mini": "00003bbe"}
RECORD = re.compile(rb"/tmp/rootfs/([ -~]{1,300})\x00")


class FirmwareError(RuntimeError):
    pass


class Record(NamedTuple):
    name: str
    mode: int
    uid: int
    gid: int
    size: int
    package: str
    start: int


def package_file(swe: str, kind: str, number: str, version: str) -> Optional[str]:
    """The package's newest file of a version ("002_174"); some versions lack one."""
    folder, stem = os.path.join(swe, kind), f"{kind}_{number}.bin."
    if not os.path.isdir(folder):
        raise FirmwareError(f"no {folder}: give the PSdZData 'swe' folder")
    names = sorted(n for n in os.listdir(folder) if n.startswith(stem + version))
    return os.path.join(folder, names[-1]) if names else None


def newest_version(swe: str) -> str:
    folder = os.path.join(swe, "swfl")
    names = sorted(n for n in os.listdir(folder) if n.startswith("swfl_00003bbf.bin.")) if os.path.isdir(folder) else []
    if not names:
        raise FirmwareError(f"{swe}: no EntryNav2 package (swfl_00003bbf)")
    return "_".join(names[-1].split(".bin.")[1].split("_")[:2])


def records(package: str, data: mmap.mmap) -> Iterator[Record]:
    for match in RECORD.finditer(data):
        at = match.start()
        if at < 40 or data[at - 8:at - 4] != b"\0\x10\0\0":  # st_blksize
            continue
        name = match[1].decode()
        if ".." in name.split("/") or name.startswith("/"):
            raise FirmwareError(f"{package}: unexpected path {name!r}")
        mode, _, uid, gid, size = struct.unpack_from("<5I", data, at - 28)
        if uid > 0xffff or gid > 0xffff:  # one file's owner was never set
            uid = gid = 0
        yield Record(name, mode, uid, gid, size, package, match.end())


def content(data: mmap.mmap, start: int, size: int) -> bytes:
    """The record's bytes, or as many as this record holds of a split file."""
    if size and data[start] == 0x78 and (data[start] * 256 + data[start + 1]) % 31 == 0:
        try:
            return zlib.decompressobj().decompress(data[start:start + size + 65536])
        except zlib.error:
            pass
    return data[start:start + size]


class Firmware:
    def __init__(self, swe: str, version: str, brand: str = "bmw") -> None:
        self.version = version
        self.maps: dict[str, mmap.mmap] = {}
        self.entries: dict[str, list[Record]] = {}
        for kind, number in PACKAGES:
            if number in PICTURES.values() and number != PICTURES[brand]:
                continue
            path = package_file(swe, kind, number, version)
            if path is None:
                continue
            with open(path, "rb") as fh:
                self.maps[path] = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
            seen: set[str] = set()
            for rec in records(path, self.maps[path]):
                if rec.name in seen and stat.S_ISREG(rec.mode):
                    self.entries[rec.name].append(rec)
                else:
                    self.entries[rec.name] = [rec]
                seen.add(rec.name)
        if "opt/hmi/bin/HmiMain3D" not in self.entries:
            raise FirmwareError(f"version {version}: no iDrive in it")

    def read(self, name: str) -> bytes:
        body = b"".join(content(self.maps[r.package], r.start, r.size) for r in self.entries[name])
        if len(body) != self.entries[name][0].size:
            raise FirmwareError(f"{name}: {len(body)} bytes of {self.entries[name][0].size}")
        return body

    def write_tar(self, out: str, below: str = "", extra: Optional[dict[str, bytes]] = None) -> None:
        """All of it, or what is in the folder `below`; `extra`: programs added to it."""
        with tarfile.open(out + ".new", "w", format=tarfile.GNU_FORMAT) as tar:
            done: set[str] = set()

            def folder(name: str) -> None:
                """The parents the packages do not list themselves."""
                if len(name) < len(below) or not name or name in done:
                    return
                folder(os.path.dirname(name))
                if name in self.entries:
                    add(name)
                else:
                    info = tarfile.TarInfo(name[len(below):])
                    info.type, info.mode = tarfile.DIRTYPE, 0o755
                    tar.addfile(info)
                    done.add(name)

            def add(name: str) -> None:
                rec = self.entries[name][0]
                info = tarfile.TarInfo(name[len(below):])
                info.mode, info.uid, info.gid = stat.S_IMODE(rec.mode), rec.uid, rec.gid
                body = b""
                if stat.S_ISLNK(rec.mode):
                    info.type = tarfile.SYMTYPE
                    info.linkname = self.read(name).rstrip(b"\0").decode()
                elif stat.S_ISDIR(rec.mode):
                    info.type = tarfile.DIRTYPE
                elif stat.S_ISREG(rec.mode):
                    body = self.read(name)
                    info.size = len(body)
                else:
                    return  # device files: the guest's devtmpfs has them
                tar.addfile(info, io.BytesIO(body) if body else None)
                done.add(name)

            for name in sorted(self.entries):
                if name not in done and name.startswith(below):
                    folder(os.path.dirname(name))
                    add(name)
            for name, body in (extra or {}).items():
                folder(os.path.dirname(name))
                info = tarfile.TarInfo(name)
                info.mode, info.size = 0o755, len(body)
                tar.addfile(info, io.BytesIO(body))
        os.replace(out + ".new", out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("swe")
    ap.add_argument("out", nargs="?", help="the tar file, or with --list a regular expression")
    ap.add_argument("--version", help="for example 002_174 (default: the newest)")
    ap.add_argument("--brand", choices=sorted(PICTURES), default="bmw")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    try:
        return run(args)
    except FirmwareError as exc:
        print(exc, file=sys.stderr)
        return 1


def run(args: argparse.Namespace) -> int:
    firmware = Firmware(args.swe, args.version or newest_version(args.swe), args.brand)
    if args.list:
        for name, recs in sorted(firmware.entries.items()):
            if not args.out or re.search(args.out, name):
                rec = recs[0]
                print(f"{stat.filemode(rec.mode)} {rec.uid:5} {rec.gid:5} {rec.size:9} {name}")
        return 0
    if not args.out:
        raise FirmwareError("an output file is needed")
    firmware.write_tar(args.out)
    print(f"EntryNav2 {firmware.version}: {len(firmware.entries)} files, {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
