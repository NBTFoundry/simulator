# SPDX-License-Identifier: MPL-2.0
"""Problems of released applications that are known and not the manager's (known-problems.json):
the application sweep shows them, and fails only for new ones.

An entry names one application, its version, the units and the problem, so another problem of
the same application, or the same one in its next version, fails the sweep again."""
from __future__ import annotations

import json
import os
import re

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "known-problems.json")
PROBLEMS = ("not installed", "not started", "ended by itself", "starves the unit", "not heard",
            "driver's source not back", "check broke off")
VERSION = re.compile(r"-(\d+(?:\.\d+)+)(?:-x86)?\.nbt$")


def load(path: str = FILE) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        entries = json.load(fh)
    for entry in entries:
        if set(entry) != {"app", "version", "targets", "problem", "why"} or entry["problem"] not in PROBLEMS:
            raise ValueError(f"{path}: not a known problem: {entry}")
    return entries


def version_of(package: str) -> str:
    """An application's version from its package's name (doom-1.4.0-x86.nbt)."""
    found = VERSION.search(package)
    return found.group(1) if found else ""


def problems(row: dict) -> list[str]:
    """What is wrong with one application of the sweep, in the words of PROBLEMS."""
    if not row["installed"]:
        return ["not installed"]
    if not row["started"]:
        return ["not started"]
    found = [] if row["running"] else ["ended by itself"]
    if row["low"] is None:
        found.append("starves the unit")
    if row["unheard"] > row["sound"]:
        found.append("not heard")
    if row["source_back"] is False:
        found.append("driver's source not back")
    # The sweep's own steps failed, such as leaving it (its note says where); a starved unit fails them too.
    if row.get("broke_off") and row["low"] is not None:
        found.append("check broke off")
    return found


def split(row: dict, target: str, entries: list[dict]) -> tuple[list[str], list[str], list[str]]:
    """(new problems, known ones, known ones that did not show this time) of one application."""
    listed = [e["problem"] for e in entries if e["app"] == row["app"] and target in e["targets"] and
              e["version"] == version_of(row["package"])]
    found = problems(row)
    return [p for p in found if p not in listed], [p for p in found if p in listed], [p for p in listed if p not in found]
