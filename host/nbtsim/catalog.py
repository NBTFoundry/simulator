# SPDX-License-Identifier: MPL-2.0
"""The public catalog's applications, downloaded and checked."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import urllib.request
from typing import Iterable

from . import paths

CATALOG = "https://nbtfoundry.github.io/catalog.json"
APPS = os.path.join(paths.CACHE_ROOT, "apps", "catalog")
PLATFORMS = {"nbt": "qnx6.5-x86", "entrynav2": "linux3.12-armv7hf"}


def packages(unit: str, only: Iterable[str] = (), url: str = CATALOG) -> list[str]:
    """The newest release's package of each application (or of `only`) that runs on the unit."""
    with urllib.request.urlopen(url, timeout=30) as response:
        listed = json.load(response)
    # NBT EVO's are the list itself, another unit's are apart. The EntryNav2 takes NBT EVO's where
    # there is none of its own (its manager refuses the few that cannot run there).
    apps = [] if unit == "evo" else listed.get("platforms", {}).get(PLATFORMS[unit], {}).get("apps", [])
    if unit != "nbt":
        own = {app["id"] for app in apps}
        apps = [*apps, *(app for app in listed["apps"] if app["id"] not in own)]
    found = []
    for app in apps:
        if app["id"] == "manager" or not app.get("releases") or (only and app["id"] not in only):
            continue
        files = [f for f in app["releases"][0]["files"] if f["name"].endswith(".nbt")]
        if files:
            found.append(_fetch(files[0]))
    return found


def _fetch(file: dict[str, str]) -> str:
    sha256 = file["sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise ValueError(f"{file['name']}: invalid SHA-256 in the catalog")
    name = os.path.basename(file["name"])
    folder = os.path.join(APPS, sha256)
    path = os.path.join(folder, name)
    if os.path.exists(path):
        with open(path, "rb") as fh:
            if hashlib.file_digest(fh, "sha256").hexdigest() == sha256:
                return path
    print(f"downloading {file['name']}", flush=True)
    with urllib.request.urlopen(file["url"], timeout=300) as response:
        data = response.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise RuntimeError(f"{file['name']}: SHA-256 differs from the catalog's")
    os.makedirs(folder, exist_ok=True)
    # Parallel sweeps may download the same content, or different builds with the same name.
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        staged = os.path.join(temp, name)
        with open(staged, "wb") as out:
            out.write(data)
        os.replace(staged, path)
    return path
