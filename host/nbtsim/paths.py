# SPDX-License-Identifier: MPL-2.0
"""Where the simulator finds its inputs and keeps its images.

`nbt-sim setup` keeps the folders it was given in ~/.config/nbt-sim/settings.json:

  qnx       the QNX 6.5 SP1 toolchain (a folder with env.sh)
  firmware  an NBT EVO firmware's files: opt/ and etc/
  nbt       NBT's /opt files (nbt_firmware.py takes them from PSdZData)
  psdzdata  BMW's flash data, for the EntryNav2's system and NBT's files
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import subprocess
from typing import Optional

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CACHE_ROOT = os.path.expanduser("~/.cache/nbt-sim")
# NBT EVO with the unit's iDrive; the small image without it is in CACHE_ROOT.
FULL_CACHE_ROOT = os.path.expanduser("~/.cache/nbt-sim-full")
CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "nbt-sim")
SETTINGS = os.path.join(CONFIG_DIR, "settings.json")
DEFAULTS = {"qnx": os.path.expanduser("~/src/tools/qnx-6.5sp1-tools")}


def settings() -> dict[str, str]:
    try:
        with open(SETTINGS, encoding="utf-8") as fh:
            found = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in found.items() if isinstance(v, str)} if isinstance(found, dict) else {}


def setting(name: str) -> Optional[str]:
    return settings().get(name) or DEFAULTS.get(name)


def save_settings(changes: dict[str, str]) -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(SETTINGS + ".new", "w", encoding="utf-8") as fh:
        json.dump({**settings(), **changes}, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(SETTINGS + ".new", SETTINGS)


def has_image(target_id: str, root: Optional[str] = None) -> bool:
    disk = "system.qcow2" if target_id == "entrynav2" else "base.qcow2"
    return os.path.exists(os.path.join(root or image_root(target_id), target_id, disk))


def has_idrive(folder: str) -> bool:
    """NBT's /opt files with iDrive among them, or its image made from such."""
    return os.path.exists(os.path.join(folder, "hmi/bin/HmiMain3D")) or os.path.exists(os.path.join(folder, "with_idrive"))


def unit_has_idrive(target_id: str) -> bool:
    """The unit set up here runs its iDrive (NBT's image may be without)."""
    return target_id != "nbt" or has_idrive(os.path.join(image_root("nbt"), "nbt"))


def default_unit() -> str:
    """The unit commands mean when none is named: the first one set up here."""
    return next((unit for unit in ("evo", "nbt", "entrynav2") if has_image(unit)), "evo")


def _guest_sources() -> str:
    """What the units' own programs are built from, as one number."""
    digest = hashlib.sha256()
    for top in ("Makefile", "common", "guest"):
        top = os.path.join(ROOT, top)
        files = [top] if os.path.isfile(top) else sorted(
            os.path.join(folder, name) for folder, _, names in os.walk(top) for name in names)
        for path in files:
            with open(path, "rb") as fh:
                digest.update(os.path.relpath(path, ROOT).encode() + b"\0" + hashlib.sha256(fh.read()).digest())
    return digest.hexdigest()


def stamp_image(folder: str) -> None:
    """Kept beside the image: the sources its programs are from."""
    with open(os.path.join(folder, "made_from"), "w", encoding="utf-8") as fh:
        fh.write(_guest_sources() + "\n")


def image_is_current(folder: str) -> bool:
    """False: made by an older simulator (or another one), whose programs may not know ours."""
    try:
        with open(os.path.join(folder, "made_from"), encoding="utf-8") as fh:
            return fh.read().strip() == _guest_sources()
    except OSError:
        return False


def image_root(target_id: str) -> str:
    """The folder of the unit's image: for NBT EVO the one with iDrive when there is one.
    NBT_SIM_CACHE=<folder>: the one there, for a test of images not yet in use."""
    if os.environ.get("NBT_SIM_CACHE"):
        return os.environ["NBT_SIM_CACHE"]
    if target_id == "evo" and os.path.exists(os.path.join(FULL_CACHE_ROOT, "evo", "base.qcow2")):
        return FULL_CACHE_ROOT
    return CACHE_ROOT


def make(*args: str, quiet: bool = False) -> None:
    """The guest programs, one unit after the other: the QNX compiler keeps its object
    beside the source, so two units' builds at once take each other's."""
    os.makedirs(os.path.join(ROOT, "build"), exist_ok=True)
    with open(os.path.join(ROOT, "build", ".lock"), "w", encoding="utf-8") as turn:
        fcntl.flock(turn, fcntl.LOCK_EX)
        subprocess.run(["make", "-C", ROOT, *args], check=True, stdout=subprocess.DEVNULL if quiet else None)
