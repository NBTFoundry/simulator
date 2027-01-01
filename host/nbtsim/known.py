# SPDX-License-Identifier: MPL-2.0
"""Problems of releases that are known (known-problems.json), an application's or the manager's own
(MANAGER): the checks show them, and fail only for new ones.

An entry names one application, its version, the units and the problem, so another problem of
the same application, or the same one in its next version, fails the sweep again."""
from __future__ import annotations

import json
import os
import re

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "known-problems.json")
MANAGER = "nbt-manager"
FOCUS = "loses iDrive's focus after ten uses"
ASIDE = "an application left with MENU"  # aside.py
FINGER = "a finger on an application without touch"  # finger.py
STALL = "a unit that stands still for some seconds"  # stall.py
SLOW_DISK = "a disk that takes its time"  # slow_disk.py
NO_LOCK = "an application on an NBT whose display cannot be locked"  # tests/verify_nbt_idrive.py
BEHIND = "the menu on an NBT with a hidden video window behind iDrive"  # tests/verify_nbt_idrive.py
INTERRUPTED = "ends as the car gives the screen back"  # interrupt.py
BLACK = "no picture"
CRASHED = "crash reports"
STAYS = "cannot be left with BACK"
# The phone's own pages take BACK, and the simulator has no phone to take them to an end.
KEEPS_BACK = ("android-auto",)
PROBLEMS = ("not installed", "not started", "ended by itself", "starves the unit", "not heard",
            "driver's source not back", "check broke off", BLACK, CRASHED, STAYS, FOCUS, ASIDE, FINGER, STALL, INTERRUPTED, NO_LOCK,
            BEHIND, SLOW_DISK)
LITTLE = 4.0  # seconds for the sweep's work at iDrive's priority; 0.1 to 0.8 beside an application that leaves it room
VERSION = re.compile(r"-(\d+(?:\.\d+)+)(?:-x86|-entrynav2)?\.nbt$")
# NBT EVO's applications are tried on the EntryNav2, which runs those made with a recent SDK. What
# the manager, or its runner, says of the others.
OTHER_UNIT = re.compile("this application is for another head unit|made before this head unit was supported")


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


def of_manager(problem: str, version: str, target: str) -> bool:
    """A known problem of this release of the manager."""
    return of_app(MANAGER, problem, version, target)


def of_app(app: str, problem: str, version: str, target: str) -> bool:
    return any(e["app"] == app and e["version"] == version and e["problem"] == problem and target in e["targets"]
               for e in load())


def for_other_unit(package: str, target: str, said: str) -> bool:
    """The EntryNav2 rightly does not run this one: an NBT EVO package, refused as such."""
    return target == "entrynav2" and not package.endswith("-entrynav2.nbt") and OTHER_UNIT.search(said) is not None


def problems(row: dict) -> list[str]:
    """What is wrong with one application of the sweep, in the words of PROBLEMS."""
    if row.get("other_unit"):
        return []
    if not row["installed"]:
        return ["not installed"]
    if not row["started"]:
        return ["not started"]
    found = [] if row["running"] else ["ended by itself"]
    if row["running"] and not row.get("picture", True):
        found.append(BLACK)
    if row.get("crashes"):
        found.append(CRASHED)
    # An application that starves the unit keeps sim-most (priority 10) from giving BACK on: it came 22 s
    # late, and the application went a second after it (mdeck-gauges, 1 Jan 2027). Told as starving below.
    if (row["running"] and not row.get("stopped", "-") and not row.get("broke_off") and row["app"] not in KEEPS_BACK
            and row["low"] is not None):
        found.append(STAYS)
    if row["low"] is None or row["low"] > LITTLE:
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
