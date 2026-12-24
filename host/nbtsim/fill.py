# SPDX-License-Identifier: MPL-2.0
"""A unit with as many applications as NBT Manager takes (tools/app_sweep.py --fill): copies of one
installed there, made on the unit, and what the manager's menu then costs."""
from __future__ import annotations

import re
import time

from .manager import ssh_rc
from .phone import ctl
from .qemu import SimSupervisor

ROOT = "/var/opt/nbt-manager"


def fill(sup: SimSupervisor, have: list[str], count: int) -> str:
    """`count` applications installed, those there (`have`) and copies of the smallest: its id."""
    listing = ssh_rc(sup, f"cd {ROOT}/apps && ls -l " + " ".join(f"{app}/bin/app" for app in have), timeout=120.0)[1]
    sizes = {words[-1].split("/")[0]: int(words[4]) for words in map(str.split, listing.splitlines())
             if len(words) > 8 and words[4].isdigit()}
    if not have:
        raise RuntimeError("no application installed to copy")
    small = min(have, key=lambda app: sizes.get(app, 1 << 40))
    script = (f"cd {ROOT} || exit 1\n"
              f"i={len(have)}\n"
              f"while [ $i -lt {count} ]; do\n"
              "  n=copy-$i\n"
              f"  for d in apps state data; do [ -d $d/{small} ] && cp -Rp $d/{small} $d/$n; done\n"
              f"  cp -p trust/apps/{small}.conf trust/apps/$n.conf || exit 1\n"
              "  i=$((i+1))\n"
              "done\n")
    rc, _, err = ssh_rc(sup, "sh -s", stdin_data=script.encode(), timeout=600.0)
    if rc:
        raise RuntimeError(f"copies of {small} not made: {err.strip()[:200]}")
    return small


def _seconds(text: str) -> float:
    """A time of `pidin times`: "1.899", "6m04s"."""
    minutes = re.fullmatch(r"(?:(\d+)h)?(\d+)m(\d+)s?", text)
    if minutes:
        return 3600.0 * int(minutes.group(1) or 0) + 60.0 * int(minutes.group(2)) + int(minutes.group(3))
    return float(text.rstrip("s"))


def cpu_times(listing: str) -> dict[tuple[str, str], float]:
    """`pidin times`: seconds of CPU per process (id, name), without its children's."""
    used: dict[tuple[str, str], float] = {}
    for line in listing.splitlines():
        words = line.split()
        if len(words) < 9 or not words[0].isdigit():
            continue
        try:
            used[words[0], words[1].rsplit("/", 1)[-1]] = _seconds(words[-4]) + _seconds(words[-3])
        except ValueError:
            continue
    return used


def linux_times(listing: str) -> dict[tuple[str, str], float]:
    """The EntryNav2's /proc/*/stat: seconds of CPU per process (id, name)."""
    used: dict[tuple[str, str], float] = {}
    for line in listing.splitlines():
        head, _, rest = line.rpartition(") ")
        pid, _, name = head.partition(" (")
        words = rest.split()
        if pid.isdigit() and len(words) > 12:
            used[pid, name] = (int(words[11]) + int(words[12])) / 100.0
    return used


def unit_times(sup: SimSupervisor) -> dict[tuple[str, str], float]:
    if sup.target.os == "linux":
        return linux_times(ssh_rc(sup, "cat /proc/[0-9]*/stat 2>/dev/null", timeout=60.0)[1])
    return cpu_times(ssh_rc(sup, "pidin times", timeout=60.0)[1])


def menu_cost(sup: SimSupervisor, seconds: float = 20.0) -> tuple[dict[str, float], dict[str, float]]:
    """Each process's share of one CPU, in percent, those under 0.3 left out: the manager's menu
    left alone, then while the knob goes through it. The kernel's idle time is in procnto's."""
    shares = []
    for turning in (False, True):
        before, start = unit_times(sup), time.monotonic()
        turned = 0
        while time.monotonic() - start < seconds or turned:
            if turning:  # there and back: iDrive's next key would move its cursor by the difference
                step = 1 if time.monotonic() - start < seconds / 2 else -1 if turned else 0
                if step:
                    ctl(sup, f"turn {step}")
                turned += step
            time.sleep(0.4)
        took, after = time.monotonic() - start, unit_times(sup)
        used = {key: 100 * (after[key] - before[key]) / took for key in after if key in before}
        shares.append({key[1]: round(share, 1) for key, share in
                       sorted(used.items(), key=lambda i: -i[1]) if share >= 0.3 and key[0] != "1"})
    return shares[0], shares[1]
