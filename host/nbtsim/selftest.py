# SPDX-License-Identifier: MPL-2.0
"""NBT Manager's self test (Settings › Self test, the manager's docs/self-test.md) on a
simulated unit, as a driver with the phone app's Self test panel open runs it.

The phone starts it (the manager's page, button `selftest-start`) while the manager is on
the screen, answers each test application's page (`selftest-answer`), and the controller
does the rest: Continue, the module's turn and push, Yes to both questions. The car's
kept report (`GET /v1/selftest`) is then judged against what this simulator can give:
SIMULATOR lists the checks that cannot pass here, and why."""
from __future__ import annotations

import re
import time
from typing import Callable, Optional

from . import drive
from .phone import SimPhone, ctl, finger

FORMS = ("manager-selftest-native", "manager-selftest-guest", "manager-selftest")
INTERACTIVE = "manager-selftest"
# The module's touch checks, by the progress its page shows while it waits for each: a tap, and a
# drag to the right. Sent at no other time: the finger would operate what is there then, the
# manager's screen (a drag to the right is BACK) or iDrive behind the application.
TOUCHES = {50: [720, 270], 66: [300, 270, 1100, 270]}

# What the simulator cannot give, by check: the results accepted for it ("s" skip, "f" fail),
# the detail they must have (a regular expression) and why. Every other check must pass; a
# skip of one fails the gate too.
SIMULATOR: dict[str, tuple[str, str, str]] = {
    # No engine computer, no gateway: the diagnostics channel has no one to ask.
    "native.diag": ("s", "", "no engine computer or gateway in the simulator"),
    "native.obd": ("s", "", "no engine computer in the simulator"),
    "native.codes": ("s", "", "no engine computer in the simulator"),
    "native.units": ("s", "", "no other units on the simulated MOST ring"),
    "native.headunit": ("s", "", "no diagnostics route to the head unit in the simulator"),
    # Emulated, the unit is too slow to feed the sound output without a break; a gap is
    # still counted and shown, the tone must still be heard (loud frames).
    "manager.audio": ("f", r"^\w+, level \d+, \d+ gaps?, \d+ grown$", "emulation too slow for a gap-free output"),
}


# The NBT's simulator in addition: an image without iDrive (the plugin's signal is then the
# simulator's), and no Wi-Fi Direct.
SIMULATOR_NBT: dict[str, tuple[str, str, str]] = {
    "manager.plugin": ("s", r"^no-idrive$", "no iDrive in this image"),
    "unit.wifi": ("s", r"^no Wi-Fi Direct$", "no Wi-Fi Direct in the NBT simulator"),
}

# The EntryNav2's phones use its own access point.
SIMULATOR_ENTRYNAV2: dict[str, tuple[str, str, str]] = {
    "unit.wifi": ("s", r"^no Wi-Fi Direct$", "the EntryNav2 has no Wi-Fi Direct"),
}

# With no test application in the release nothing plays and nothing is asked.
NOTHING_RAN: dict[str, tuple[str, str, str]] = {
    "manager.audio": ("s", r"^no mixer$", "no test application: nothing played"),
    "you.screen": ("s", r"^not asked$", "no test application: nothing asked"),
    "you.sound": ("s", r"^not asked$", "no test application: nothing asked"),
}

# What the manager itself skips as not for this unit or release (the NBT's has no test
# applications and no shim).
NOT_HERE = ("not in this release", "not on this unit")


def ran(rows: list[tuple[str, str, str]]) -> bool:
    """Whether a test application ran (one of its forms started)."""
    return any(key.endswith(".start") and result == "p" for key, result, _ in rows)


def accepted(key: str, result: str, detail: str, target: str = "evo", nothing_ran: bool = False) -> Optional[str]:
    """Why the simulator accepts a result that is not a pass; None when it does not."""
    if result == "p":
        return None
    if result == "s" and detail in NOT_HERE:
        return "not for this unit"
    tables = [SIMULATOR] + ([SIMULATOR_NBT] if target == "nbt" else []) + \
        ([SIMULATOR_ENTRYNAV2] if target == "entrynav2" else []) + ([NOTHING_RAN] if nothing_ran else [])
    for table in tables:
        known = table.get(key)
        if known and result in known[0] and (not known[1] or re.search(known[1], detail)):
            return known[2]
    return None


def last_report(phone: SimPhone) -> tuple[int, str, list[tuple[str, str, str]]]:
    """The car's kept report: (unix time, manager version, [(group.check, p|f|s, detail)]);
    time 0 before the first."""
    status, data = phone.request("GET", "/v1/selftest")
    lines = data.decode("utf-8", "replace").splitlines()
    head = lines[0].split("\t") if lines else []
    if status != 200 or len(head) < 3 or head[0] != "SELFTEST1":
        return 0, "", []
    rows = []
    for line in lines[1:]:
        fields = (line.split("\t", 2) + ["", ""])[:3]
        if fields[0]:
            rows.append((fields[0], fields[1], fields[2]))
    return int(head[1]), head[2], rows


def _page(phone: SimPhone, app: str) -> str:
    """The application's page; "" when it does not run."""
    status, data = phone.request("POST", "/v1/companion", f"{app}\n".encode())
    return data.decode("utf-8", "replace") if status == 200 and data.startswith(b"COMPANION\tready") else ""


def touch_for(page: str, log: Callable[[], str]) -> list[int]:
    """The touch the module waits for, once the finger reaches it (the manager's log); [] none."""
    progress = re.search(r"^progress\t[^\t\n]*\t(\d+)", page, re.MULTILINE)
    wanted = TOUCHES.get(int(progress[1]), []) if progress else []
    taken = re.findall(r"touch: (.+)", log()) if wanted else []
    return wanted if taken and taken[-1].strip() == "taken for the shown application" else []


def under_way(phone: SimPhone) -> bool:
    """The manager's own page: its toggle `selftest` on while a test runs."""
    status, data = phone.request("POST", "/v1/companion", b"manager\n")
    return status == 200 and any(line.startswith("toggle\tselftest\t") and line.endswith("\t1")
                                 for line in data.decode("utf-8", "replace").splitlines())


def run(phone: SimPhone, log: Callable[[str], None] = print, timeout: float = 900.0) -> list[tuple[str, str, str]]:
    """The self test from the phone, the manager on the screen; the new report's rows."""
    sup = phone.sup
    before = last_report(phone)[0]
    status, data = phone.request("POST", "/v1/companion/event", b"manager\tselftest-start\t\n")
    log(f"self test: start from the phone: HTTP {status} {data.decode('utf-8', 'replace').strip()}")
    if status != 200:
        raise RuntimeError(f"the manager refused the self test: HTTP {status} {data!r}")
    answered: set[str] = set()
    controlled = started = False
    errors = 0
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            stamp, version, rows = last_report(phone)
            if stamp and stamp != before:
                log(f"self test: report of {version}: {len(rows)} checks")
                return rows
            if not started:
                started = under_way(phone)  # pressed before, a key would act on the list
                if not started:
                    time.sleep(1.0)
                    continue
                log("self test: under way")
            running, page = None, ""
            for app in FORMS:
                if app in answered and app != INTERACTIVE:
                    continue  # answered: the phone app reads it no more
                page = _page(phone, app)
                if page:
                    running = app
                    if app not in answered:
                        reply = phone.request("POST", "/v1/companion/event", f"{app}\tselftest-answer\t\n".encode())
                        log(f"self test: {app} runs; the phone answers its page: HTTP {reply[0]}")
                        answered.add(app)
                    break
        except (OSError, RuntimeError) as exc:  # the manager busy: asked again in a moment
            if phone.sup.graphics_lost():
                raise RuntimeError(phone.sup.graphics_lost()) from exc
            errors += 1
            log(f"self test: the phone's request failed ({exc}; {phone.refused} refused so far)")
            if errors > 20:
                raise
            time.sleep(5.0)
            continue
        if running == INTERACTIVE and not controlled:
            ctl(sup, "turn 1")  # the module's controller check: a turn, then a push
            ctl(sup, "push")
            controlled = True
        elif running == INTERACTIVE:
            touch = touch_for(page, lambda: drive.manager_log(sup)) if sup.target.id == "evo" else []
            if touch:
                finger(sup, touch)
        elif running is None:
            # Continue (before the first application) and Yes to both questions (the
            # focus starts on it); between the steps a press is ignored.
            ctl(sup, "push")
        time.sleep(2.0)
    raise RuntimeError(f"no self test report within {timeout:.0f} s")


def judge(rows: list[tuple[str, str, str]], target: str = "evo") -> list[str]:
    """What does not pass as it should here: one line each (empty: the gate passes)."""
    problems = []
    for key, result, detail in rows:
        if result != "p" and accepted(key, result, detail, target, not ran(rows)) is None:
            problems.append(f"{key} {'FAIL' if result == 'f' else 'skip'}: {detail}")
    if not any(key == "manager.release" for key, _, _ in rows):
        problems.append("manager.release missing from the report")
    return problems


def markdown(rows: list[tuple[str, str, str]], version: str, target: str = "evo") -> str:
    names = {"p": "pass", "f": "**FAIL**", "s": "skip"}
    lines = [f"# Self test: NBT Manager {version}", "", "| Check | Result | Detail | In the simulator |",
             "| --- | --- | --- | --- |"]
    for key, result, detail in rows:
        lines.append(f"| {key} | {names.get(result, result)} | {detail} | {accepted(key, result, detail, target, not ran(rows)) or ''} |")
    return "\n".join(lines) + "\n"
