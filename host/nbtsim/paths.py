# SPDX-License-Identifier: MPL-2.0
"""Where the simulator finds its inputs and keeps its images.

`nbt-sim setup` keeps the folders it was given in ~/.config/nbt-sim/settings.json:

  qnx       the QNX 6.5 SP1 toolchain (a folder with env.sh)
  firmware  an NBT EVO firmware's files: opt/ and etc/
  nbt       NBT's /opt files for the controller (tools/nbt_unit_opt.py)
  psdzdata  BMW's flash data, for the EntryNav2's system
"""
from __future__ import annotations

import json
import os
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


def image_root(target_id: str) -> str:
    """The folder of the unit's image: for NBT EVO the one with iDrive when there is one."""
    if target_id == "evo" and os.path.exists(os.path.join(FULL_CACHE_ROOT, "evo", "base.qcow2")):
        return FULL_CACHE_ROOT
    return CACHE_ROOT
