#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Every application on one simulated unit, as a driver would try them.

One clean unit with NBT Manager (the newest release in ~/.cache/nbt-sim/releases, or
--release), then for each application package: installed from the phone (Install on the
car), opened with the controller, left running --seconds, its picture, sound, log and
crash reports taken, then left with BACK, held until it goes (at most the 5 s after which the
manager's forced escape stops it). A report (report.md) and the screenshots go to --out.
NBT EVO needs the full image (iDrive, where the manager takes the controller): the manager is
opened from its entry in Media/Radio. The EntryNav2 gets NBT EVO's packages where the catalog has
none of its own; those the manager or its runner refuses as made for another unit do not count.

  tools/app_sweep.py [--target nbt] [--only doom,gauges] [--seconds 15] [--self-test] [packages...]

--self-test first runs the manager's self test on the clean unit (host/nbtsim/selftest.py:
started from the phone, answered with the controller), its report in selftest.md; --no-apps
runs it alone.

--fill N then copies the smallest application until N are installed and says what the manager's
menu costs with them (host/nbtsim/fill.py; the manager takes 64, 16 up to 0.51).

On NBT and the EntryNav2 the first application that ran is then left for iDrive with MENU, as it
starts and later, and brought back by its App shortcut (host/nbtsim/aside.py). On NBT EVO one that
does not take the touch screen is touched: iDrive behind it must not move (host/nbtsim/finger.py),
and a number key pressed over it must not reach iDrive, but must over one that leaves them to it
(host/nbtsim/number_keys.py).
Android Auto there asks for the screen while iDrive shows its welcome screen, as when the driver
gets back in the car, and must get it, with the touch screen and the controller; over iDrive's options panel,
which refuses the same way, by iDrive's own handover (host/nbtsim/welcome.py).
Reverse gear, telephone calls and spoken prompts then come over one that is heard, which must come
back from each with its sound, and Gauges with its text on the cluster (host/nbtsim/interrupt.py).
iDrive's language is then changed in its own settings, which the manager must follow; --languages
also opens the manager's pages in all thirteen languages and finds the texts that have no room, the
pictures in languages/index.html (host/nbtsim/languages.py).
On NBT EVO and NBT the unit then stands still for some seconds, which the menu must outlive
(host/nbtsim/stall.py), and its disk answers only now and then while the knob is turned
(host/nbtsim/slow_disk.py).

Without packages: the newest release of every application in the public catalog
(--catalog) for the target's platform, downloaded and checked (SHA-256) into
~/.cache/nbt-sim/apps/catalog. NBT runs under the QEMU lock
/tmp/user/<uid>/nbt-qnx-vm.lock, as every QNX VM of this machine.

While each runs, a fixed piece of work is timed at priority 10, below applications and iDrive:
an application that keeps the CPU starves it ("starved" in the report). The sweep's own SSH
runs above the applications for that.

On NBT EVO a driver's Bluetooth music plays from the start (its audio connection, sim-most):
an application is heard only through a connection of its own, as in a car ("not heard" in the
report: what it played without one), and the music's must be there again after it.

Exit status 0 when every application installed, started, still ran at the end, was heard if it
played, had a picture, left no crash report, went with BACK, gave the driver's source back and
starved nothing, the manager never ended by itself (host/nbtsim/manager_end.py), the one left with MENU came back when
asked and only then, no finger or number key reached iDrive behind one, the manager spoke iDrive's language, the menu outlived a unit that stood still,
and the self test (when run) passed all but what the simulator cannot give. A problem listed in
host/nbtsim/known-problems.json is shown and does not count.
"""
from __future__ import annotations

import argparse
import fcntl
import os
import re
import signal
import subprocess
import sys
import time
from typing import Callable, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from nbtsim.manager_end import Watch  # noqa: E402
from nbtsim.manager import LAUNCHER, bootstrap_manager, newest_release, release_info, ssh_rc  # noqa: E402
from nbtsim.phone import SimPhone, ctl, install_package, wait_for  # noqa: E402
from nbtsim.qemu import AlreadyRunning, SimSupervisor  # noqa: E402
from nbtsim import (aside, catalog, drive, fill, finger, interrupt, known, languages, number_keys, selftest,  # noqa: E402
                    slow_disk, stall, update, welcome)
from nbtsim.drive import DEBUG_LOG, back_to_apps, gui_live, open_manager, shown_screen  # noqa: E402
from nbtsim.ssh_util import wait_for_ssh  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402

def loud_frames(sup: SimSupervisor) -> int:
    """Sound so far, as frames louder than 64."""
    if sup.target.qemu_sound:
        from simtest import wav_tone

        return wav_tone(os.path.join(sup.run_dir, "sound.wav"))[1]
    return int(sup.gpu.audio().get("loud_frames", 0)) if sup.gpu else 0


MUSIC = "0xc7"  # the driver's source: Bluetooth audio
STATUS_LOUD = re.compile(r"loud (\d+) heard (\d+) not")


def unheard_frames(sup: SimSupervisor) -> int:
    """Loud frames played so far into an input whose audio connection was not built (NBT EVO)."""
    if sup.target.qemu_sound or sup.target.os == "linux":
        return 0
    return sum(int(n) for _, n in STATUS_LOUD.findall(ssh_rc(sup, "sim-ioamp status", timeout=60.0)[1]))


def connections(sup: SimSupervisor) -> list[str]:
    return [line.split()[0] for line in ssh_rc(sup, "sim-most ctl conn list", timeout=60.0)[1].splitlines() if line]


def source_back(sup: SimSupervisor) -> Optional[bool]:
    """Whether the car plays the driver's music again and nothing of ours is left built (None:
    no audio connections on this unit). The manager's mixer closes 3 s after the last sound."""
    if sup.target.qemu_sound or sup.target.os == "linux":
        return None
    return wait_for(lambda: sorted(connections(sup)) == sorted(["0x1c1", MUSIC]), 15.0)


def start_alone(sup: SimSupervisor) -> None:
    """The unit started, once no other sweep has it (each unit has one profile and port for them)."""
    said = False
    while True:
        try:
            return sup.start()
        except AlreadyRunning:
            if not said:
                print("app_sweep: another sweep has this unit; waiting until it is done", flush=True)
            said = True
            time.sleep(10.0)


def start_idrive(sup: SimSupervisor) -> int:
    """iDrive started with the manager's plugin (and NBT EVO's shim), as the unit starts it; the
    focus id of the manager's entry in its menu."""
    ssh_rc(sup, f": > {DEBUG_LOG}")
    drive.start_screen(sup, True, True)

    def ready() -> bool:
        if "rc=" in ssh_rc(sup, "cat /tmp/hmi.log", timeout=60.0)[1]:
            raise SystemExit("app_sweep: iDrive stopped while starting (/tmp/hmi.log)")
        return drive.state(sup) == drive.MAIN_MENU[sup.target.id] and (
            not sup.target.hmi_partition or "shim loaded" in ssh_rc(sup, f"cat {DEBUG_LOG}", timeout=60.0)[1])

    if not wait_for(ready, 480.0, 5.0):
        raise SystemExit("app_sweep: iDrive's main menu with the manager's plugin did not come up")
    time.sleep(15.0)  # its applications finish starting
    return drive.entry_of(sup)


FOCUS_USES = 6  # of ten; one application takes four at most


def spare_focus(sup: SimSupervisor, out: str) -> None:
    """A manager whose focus event NBT's iDrive refuses after ten uses (known.FOCUS): iDrive started
    again before that, so the problem does not hide what the next applications do."""
    log = ssh_rc(sup, f"cat {DEBUG_LOG}", timeout=60.0)[1]
    if log.count("focus event 50 begin") < FOCUS_USES:
        return
    print("app_sweep: iDrive started again, before it refuses the manager its focus (known problem)", flush=True)
    with open(os.path.join(out, "manager-debug.log"), "a", encoding="utf-8") as fh:
        fh.write(log)
    drive.stop_screen(sup)
    start_idrive(sup)


def crashes(phone: SimPhone, app: str) -> list[str]:
    _, data = phone.request("POST", "/v1/crashes", f"{app}\n".encode())
    return [line for line in data.decode("utf-8", "replace").splitlines()[1:] if line]


def new_row(package: str) -> dict:
    return {"package": os.path.basename(package), "path": package, "app": "?", "installed": False, "started": False,
            "running": False, "picture": False, "sound": 0, "unheard": 0, "source_back": None, "log": 0, "crashes": 0, "low": None, "stopped": "",
            "broke_off": False, "other_unit": False, "touch": finger.takes_touch(package),
            "number_keys": finger.asks_for(package, "number-keys"),
            "note": ""}


# A fixed amount of shell work, timed at priority 10 (the unit's default, below applications and
# iDrive; as any other program on the EntryNav2): an application that keeps the CPU at its own
# priority starves it.
BUSY = "/tmp/sweep-busy.sh"
BUSY_SCRIPT = b"i=0\nwhile test $i -lt 3000\ndo i=$((i+1))\ndone\n"
STARVED = 20.0


def low_priority_seconds(sup: SimSupervisor) -> Optional[float]:
    """How long the work takes at priority 10 now (None: not done in STARVED seconds)."""
    start = time.monotonic()
    try:
        rc = ssh_rc(sup, f"{'' if sup.target.os == 'linux' else 'on -p 10 '}sh {BUSY}", timeout=STARVED)[0]
    except subprocess.TimeoutExpired:
        return None
    return round(time.monotonic() - start, 1) if rc == 0 else None


def stop(sup: SimSupervisor, phone: SimPhone, app: str, entry: int) -> str:
    """BACK, as a driver leaves an application: held until it goes, at most the 5 s after
    which the manager's forced escape stops it and closes the manager (opened again here to
    ask). How it went: "BACK", "BACK held 5 s", or ""."""

    def running() -> Optional[bool]:  # None: no manager to ask (closing or closed)
        try:
            return phone.apps().get(app, ("", True))[1]
        except OSError:
            return None

    held = drive.leave_app(sup, lambda: running() is False)
    if held >= 4.5:
        time.sleep(2.0)
        open_manager(sup, entry)  # the forced escape closed it
    if wait_for(lambda: running() is False, 15.0):
        return "BACK" if held < 4.5 else "BACK held 5 s"
    return ""


def end_app(sup: SimSupervisor, phone: SimPhone, app: str, entry: int) -> bool:
    """An application the escape left running (it holds iDrive itself, as Android Auto does):
    its processes ended from the shell, as no driver can, so the next one starts clean."""

    def pids() -> list[str]:  # not from the manager, which may be closed
        listing = ssh_rc(sup, "ps -o pid,args" if sup.target.os == "linux" else "pidin -f a arg", timeout=60.0)[1]
        return [line.split()[0] for line in listing.splitlines()
                if f"/apps/{app}/" in line and line.split()[0].isdigit()]

    for signal, seconds in (("TERM", 20.0), ("KILL", 10.0)):
        left = pids()
        if left:
            ssh_rc(sup, f"kill -{signal} " + " ".join(left))
            wait_for(lambda: not pids(), seconds, 1.0)
    open_manager(sup, entry)
    return wait_for(lambda: not phone.apps().get(app, ("", False))[1], 10.0)


def what_runs(sup: SimSupervisor) -> str:
    """The unit's threads, where the manager's processes wait, and who has the CPU (times twice, 10 s
    apart), for whoever reads the report of an application that broke the sweep off."""
    if sup.target.os == "linux":
        return ssh_rc(sup, "top -b -n 1; for t in /proc/[0-9]*/task/*; do echo $t $(cat $t/comm $t/wchan); done", timeout=60.0)[1]
    listing = ssh_rc(sup, "pidin -f anpJB; pidin -f a arg", timeout=60.0)[1]
    text = [listing]
    for pid in sorted({l.split()[0] for l in listing.splitlines() if "/nbt-manager/" in l and l.split()[0].isdigit()}):
        text.append(f"\n== {pid}\n" + ssh_rc(sup, f"pidin -p {pid} regs", timeout=60.0)[1])
    for _ in range(2):
        text.append("\n== times\n" + ssh_rc(sup, "pidin times", timeout=60.0)[1])
        time.sleep(10.0)
    return "".join(text)


def sweep_one(sup: SimSupervisor, phone: SimPhone, package: str, seconds: float, out: str, row: dict,
              entry: int) -> None:
    open_manager(sup, entry)
    menu = sup.gpu.screenshot(os.path.join(out, "menu.png"))
    menu_bytes = open(menu["path"], "rb").read()
    before = phone.apps()
    result = install_package(phone, package, log=lambda text: print(f"  {text}", flush=True),
                             shown=lambda: shown_screen(sup) == "review")
    row["installed"] = result[1:2] == ["installed"]
    added = sorted(set(phone.apps()) - set(before))
    if not row["installed"] or len(added) != 1:
        row["note"] = " ".join(result[1:]) or "not installed"
        row["other_unit"] = known.for_other_unit(package, sup.target.id, row["note"])
        if row["other_unit"]:  # OK, as a driver: the manager still ends this session, and with it a next upload
            if wait_for(lambda: shown_screen(sup) == "result", 10.0):  # else a press would open what is there
                time.sleep(1.5)
                ctl(sup, "push")
                wait_for(lambda: shown_screen(sup) == "apps", 5.0)
            return
        name = os.path.basename(package)
        sup.gpu.screenshot(os.path.join(out, f"{name}.not-installed.png"))
        with open(os.path.join(out, f"{name}.manager.log"), "w", encoding="utf-8") as fh:
            fh.write(ssh_rc(sup, f"cat {DEBUG_LOG}; cat /tmp/hmi-context", timeout=60.0)[1])
        return
    app = row["app"] = added[0]
    loud, unheard = loud_frames(sup), unheard_frames(sup)
    time.sleep(1.5)  # the result on the screen: Open, left of OK
    ctl(sup, "turn -1")
    ctl(sup, "push")
    row["started"] = wait_for(lambda: phone.apps().get(app, ("", False))[1], 20.0)
    time.sleep(seconds)
    row["running"] = phone.apps().get(app, ("", False))[1]
    shot = sup.gpu.screenshot(os.path.join(out, f"{app}.png"))
    row["picture"] = bool(shot.get("non_blank")) and open(shot["path"], "rb").read() != menu_bytes
    row["sound"] = loud_frames(sup) - loud
    row["low"] = low_priority_seconds(sup)
    row["unheard"] = unheard_frames(sup) - unheard
    log = phone.app_log(app)
    row["log"] = len(log)
    row["other_unit"] = not row["running"] and known.for_other_unit(package, sup.target.id, log)
    with open(os.path.join(out, f"{app}.log"), "w", encoding="utf-8") as fh:
        fh.write(log)
    found = crashes(phone, app)
    row["crashes"] = len(found)
    for i, line in enumerate(found[:2]):
        fields = line.split("\t")
        _, report = phone.request("POST", "/v1/crashes/read", f"{fields[0]}\t{fields[1]}\n".encode())
        with open(os.path.join(out, f"{app}.crash{i}.txt"), "wb") as fh:
            fh.write(report)
    if row["running"]:
        row["stopped"] = stop(sup, phone, app, entry)
        if not row["stopped"]:
            ended = end_app(sup, phone, app, entry)
            row["note"] = "ended by the sweep afterwards" if ended else "could not be ended"
    row["source_back"] = source_back(sup)
    if row["source_back"] is False:
        row["note"] = f"{row['note']} connections left: {' '.join(connections(sup))}".strip()
        for left in connections(sup):  # as a driver picks the music again
            if left not in ("0x1c1", MUSIC):
                ssh_rc(sup, f"sim-most ctl conn remove {left}")
        ssh_rc(sup, f"sim-most ctl conn build {MUSIC}")


def self_test(sup: SimSupervisor, phone: SimPhone, out: str, entry: int) -> tuple[list[str], str]:
    """The manager's self test on the clean unit: (what did not pass as it should, a summary);
    its report in selftest.md and selftest.txt."""
    print("\n== the manager's self test", flush=True)
    try:
        open_manager(sup, entry)
        loud = loud_frames(sup)
        rows = selftest.run(phone, log=lambda text: print(f"  {text}", flush=True))
    except Exception as exc:
        problems = [f"{type(exc).__name__}: {exc}"[:200]]
        try:
            sup.gpu.screenshot(os.path.join(out, "selftest-failed.png"))
            with open(os.path.join(out, "selftest-failed.log"), "w", encoding="utf-8") as fh:
                fh.write(drive.manager_log(sup))
        except Exception:
            pass
        return problems, f"self test: **did not run**: {problems[0]}"
    sup.gpu.screenshot(os.path.join(out, "selftest.png"))
    sound = loud_frames(sup) - loud
    version = selftest.last_report(phone)[1]
    _, text = phone.request("GET", "/v1/selftest")
    with open(os.path.join(out, "selftest.txt"), "wb") as fh:
        fh.write(text)
    problems = selftest.judge(rows, sup.target.id)
    if any(key == "manager.plugin" and result != "p" for key, result, _ in rows) and drive.has_idrive(sup):
        problems.append("the plugin is not loaded, with an iDrive to load it")
    if sound <= 0 and selftest.ran(rows):  # the module's rising tone
        problems.append("no sound from the tone (loud frames)")
    summary = (f"self test: {sum(r[1] == 'p' for r in rows)} passed, {sum(r[1] == 'f' for r in rows)} failed, "
               f"{sum(r[1] == 's' for r in rows)} skipped; tone {sound} loud frames; "
               + ("as expected in the simulator" if not problems else "**not as expected**: " + "; ".join(problems)))
    with open(os.path.join(out, "selftest.md"), "w", encoding="utf-8") as fh:
        fh.write(selftest.markdown(rows, version, sup.target.id) + "\n" + summary + "\n")
    print(f"  {summary}", flush=True)
    return problems, summary


def leaves(row: dict) -> bool:
    """An application that ran and ended with BACK: not one that holds iDrive itself, as Android Auto does,
    and runs on without a screen."""
    return bool(row["running"] and row["stopped"] and not row.get("broke_off"))


CHECKS = ("left aside", "finger", "number keys", "interruptions", "languages", "stall", "slow disk", "welcome")
ENDS_KNOWN = {"stall": known.STALL, "slow disk": known.SLOW_DISK}  # steps whose listed problem ends the manager
BESIDE = 45  # its port, after the unit's own


# The units each check is for; on another there is nothing to look at.
FOR = {"left aside": ("nbt", "entrynav2"), "finger": ("evo",), "number keys": ("evo",), "stall": ("evo", "nbt"),
       "slow disk": ("evo", "nbt"),
       "welcome": ("evo",)}


def not_checked(said: dict[str, str], target: str) -> list[str]:
    """The checks asked for that did not look, though this unit has what they look at: the application
    they need is missing, or iDrive is. release-check --record does not let one pass."""
    return [name for name, line in said.items() if not line and target in FOR.get(name, (target,))]


def one_line(name: str, check: Callable[[], str]) -> str:
    """A check after the applications: what it says, also when it breaks off; the report is written all the same."""
    try:
        said = check()
    except Exception as exc:
        said = f"{name}: FAILED, the check broke off: {type(exc).__name__}: {exc}"[:300]
    if said:
        print(f"  {said}", flush=True)
    return said


def left_aside(sup: SimSupervisor, rows: list[dict], manager: str) -> str:
    """The first application that ran, left for iDrive with MENU and brought back (aside.py); one line."""
    target, app = sup.target.id, next((r["app"] for r in rows if leaves(r)), "")
    if target == "evo" or not app or not drive.has_idrive(sup):
        return ""
    print(f"\n== {app} left with MENU and brought back", flush=True)
    wrong = aside.check(sup, app)
    if wrong and known.of_manager(known.ASIDE, manager, target):
        return f"left aside: known problem of NBT Manager {manager}: {wrong}"
    return f"left aside: FAILED, {wrong}" if wrong else f"left aside: OK, {app} comes back when asked, and only then"


def interrupted(sup: SimSupervisor, phone: SimPhone, rows: list[dict], manager: str, out: str) -> str:
    """Reverse gear, telephone calls and spoken prompts over an application that is heard, then Gauges'
    text on the cluster through them (interrupt.py); one line."""
    target, ran = sup.target.id, [r for r in rows if leaves(r)]
    row = next((r for r in ran if r["sound"]), ran[0] if ran else None)
    if not row or not drive.has_idrive(sup):
        return ""
    app = row["app"]
    print(f"\n== reverse gear, calls and prompts over {app}", flush=True)
    text = target != "nbt" and any(r["app"] == interrupt.GAUGES for r in ran)

    def check() -> list[str]:
        found = interrupt.check(sup, app, lambda: loud_frames(sup))
        if target == "nbt":
            found += interrupt.again(sup, app, lambda: loud_frames(sup))
        return found + (interrupt.cluster(sup, phone) if text else [])

    since = drive.log_end(sup)
    wrong = check()
    if wrong and interrupt.stood_still(drive.log_since(sup, since)):
        # This PC had no time for the unit, which a car's never lacks: once more, from a fresh start.
        print(f"  the unit stood still again and again meanwhile: {'; '.join(wrong)}; once more", flush=True)
        update.restart(sup)
        wrong = check()
    if wrong and all(interrupt.ENDED in w for w in wrong) and known.of_manager(known.INTERRUPTED, manager, target):
        return f"interruptions: known problem of NBT Manager {manager}: {'; '.join(wrong)}"
    if wrong:
        with open(os.path.join(out, "interruptions.txt"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(wrong) + "\n\n" + what_runs(sup) + "\n== the manager's log\n" + drive.manager_log(sup))
    return "interruptions: " + (f"FAILED, {'; '.join(wrong)}" if wrong else
                                f"OK, {app} comes back from each" + (", the text on the cluster too" if text else ""))


def spoken(sup: SimSupervisor, phone: SimPhone, rows: list[dict], pages: bool, out: str) -> str:
    """The manager in iDrive's language as that changes, and (`pages`) its pages in every one (languages.py);
    one line."""
    if not drive.has_idrive(sup):
        return "languages: FAILED, the pages need iDrive" if pages else ""
    print("\n== iDrive's language changed", flush=True)
    follows = languages.follows(sup)
    if follows or not pages:
        return "languages: " + (f"FAILED, {follows}" if follows else "OK, the manager follows iDrive's")
    row = next((r for r in rows if r["app"] == interrupt.GAUGES and r["installed"]), None)
    if not row:
        return "languages: FAILED, the pages need Gauges, which is not installed"
    wrong = languages.check(sup, phone, row["app"], row["path"], os.path.join(out, "languages"),
                            say=lambda text: print(f"  {text}", flush=True))
    return "languages: " + (f"FAILED, {'; '.join(wrong)}" if wrong else "OK, the manager follows iDrive's, every page has room")


def finger_behind(sup: SimSupervisor, phone: SimPhone, rows: list[dict], manager: str, entry: int) -> str:
    """NBT EVO: the first application that ran and does not take the touch screen, touched (finger.py); one line."""
    app = next((r["app"] for r in rows if leaves(r) and not r["touch"]), "")
    if sup.target.id != "evo" or not app:
        return ""
    print(f"\n== {app} touched, which does not take the touch screen", flush=True)
    wrong = finger.check(sup, app)
    if not wrong:
        return "finger: OK, iDrive does not see one that an application does not take"
    end_app(sup, phone, app, entry)  # aside: it would keep the next from starting
    if known.of_manager(known.FINGER, manager, sup.target.id):
        return f"finger: known problem of NBT Manager {manager}: {wrong}"
    return f"finger: FAILED, {wrong}"


def number_key(sup: SimSupervisor, phone: SimPhone, rows: list[dict], entry: int) -> str:
    """NBT EVO: a number key over the first application that ran of each kind (number_keys.py); one line."""
    if sup.target.id != "evo":
        return ""
    ran = [r for r in rows if leaves(r)]
    tried = []
    for left in (False, True):
        app = next((r["app"] for r in ran if r["number_keys"] is left), "")
        if not app:
            continue
        print(f"\n== a number key over {app}", flush=True)
        wrong = number_keys.check(sup, app, left)
        if wrong:
            end_app(sup, phone, app, entry)
            return f"number keys: FAILED, {wrong}"
        tried.append(f"{'left to iDrive by' if left else 'kept from iDrive with'} {app}")
    return f"number keys: OK, {', '.join(tried)}" if tried else ""


def stood_still(sup: SimSupervisor, manager: str) -> str:
    """NBT EVO and NBT: the manager on a unit that stands still for some seconds (stall.py); one line."""
    if sup.target.os == "linux":
        return ""
    print("\n== the unit stands still for some seconds", flush=True)
    wrong = stall.check(sup)
    if wrong and known.of_manager(known.STALL, manager, sup.target.id):
        return f"stall: known problem of NBT Manager {manager}: {wrong}"
    return f"stall: FAILED, {wrong}" if wrong else "stall: OK, the menu outlives it"


def disk_slow(sup: SimSupervisor, manager: str) -> str:
    """NBT EVO and NBT: the manager on a unit whose disk takes its time (slow_disk.py); one line."""
    if sup.target.os == "linux":
        return ""
    print("\n== the unit's disk takes its time", flush=True)
    wrong = slow_disk.check(sup)
    if wrong and known.of_manager(known.SLOW_DISK, manager, sup.target.id):
        return f"slow disk: known problem of NBT Manager {manager}: {wrong}"
    return f"slow disk: FAILED, {wrong}" if wrong else "slow disk: OK, the menu stays and takes the knob"


def back_in_the_car(sup: SimSupervisor, phone: SimPhone, rows: list[dict], entry: int) -> str:
    """NBT EVO: Android Auto over iDrive's welcome screen (welcome.py); one line."""
    row = next((r for r in rows if r["app"] == welcome.HOLDS), None)
    if sup.target.id != "evo" or not row:
        return ""
    print(f"\n== {welcome.HOLDS} over iDrive's welcome screen", flush=True)
    wrong = welcome.check(sup, welcome.HOLDS) if row["running"] else f"{welcome.HOLDS} does not run"
    end_app(sup, phone, welcome.HOLDS, entry)
    return f"welcome: FAILED, {wrong}" if wrong else f"welcome: OK, {welcome.HOLDS} has the screen, the touch and the knob"


def fill_unit(sup: SimSupervisor, phone: SimPhone, count: int, entry: int, out: str) -> str:
    """--fill: the menu with the applications there are, then with `count`; one line on both."""
    open_manager(sup, entry)
    have, (idle, turning) = sorted(phone.apps()), fill.menu_cost(sup)
    print(f"  menu with {len(have)}: left alone {idle}, turning {turning} (% of a CPU)", flush=True)
    ctl(sup, "key back")  # closed, and opened on the new list
    wait_for(lambda: not gui_live(sup), 20.0)
    small = fill.fill(sup, have, count)  # the phone is answered while the manager is open
    started = time.monotonic()
    open_manager(sup, entry)
    opened = time.monotonic() - started
    sup.gpu.screenshot(os.path.join(out, "filled.png"))
    idle, turning = fill.menu_cost(sup)
    sup.gpu.screenshot(os.path.join(out, "filled-turned.png"))
    listed = len(phone.apps()) if gui_live(sup) else 0
    print(f"  menu with {listed} (copies of {small}), open after {opened:.0f} s: left alone {idle}, "
          f"turning {turning} (% of a CPU)", flush=True)
    lasting = gui_live(sup)
    ok = listed == count and lasting
    return f"fill: {'OK' if ok else 'FAILED'}, {listed} of {count} listed, the menu {'stays open' if lasting else 'closed'}"


def apps_summary(rows: list[dict], target: str) -> tuple[bool, str]:
    """(nothing new is wrong, one line on the applications)."""
    entries = known.load()
    new, old = [], []
    for r in rows:
        name = f"{r['app']} {known.version_of(r['package'])}" if r["app"] != "?" else r["package"]
        bad, listed, _ = known.split(r, target, entries)
        new += [f"{name} ({', '.join(bad)})"] if bad else []
        old += [f"{name} ({', '.join(listed)})"] if listed else []
    text = f"apps: {'FAILED: ' + '; '.join(new) if new else 'OK'}, {len(rows)} tried"
    others = sum(r["other_unit"] for r in rows)
    text += f", {others} of them not made for this unit" if others else ""
    return not new, text + (f", known problem: {'; '.join(old)}" if old else "")


def report(rows: list[dict], manager: str, target: str, out: str) -> str:
    yes = lambda v: "yes" if v else "**no**"  # noqa: E731
    lines = [f"# Application sweep: {target}, NBT Manager {manager}", "",
             "| Package | Installed | Started | Running at the end | Picture | Sound (loud frames) | Played, not heard | "
             "Driver's music back | Log (bytes) | Crash reports | Priority 10 work (s) | Left by | Result | Note |",
             "|" + " --- |" * 14]
    entries = known.load()
    for r in rows:
        new, old, gone = known.split(r, target, entries)
        result = "; ".join([f"**{p}**" for p in new] + [f"known: {p}" for p in old] +
                           [f"known problem not seen: {p}" for p in gone]) or \
            ("not made for this unit" if r["other_unit"] else "pass")
        back = "-" if r["source_back"] is None else yes(r["source_back"])
        lines.append(f"| {r['package']} | {yes(r['installed'])} | {yes(r['started'])} | {yes(r['running'])} | "
                     f"{yes(r['picture'])} | {r['sound']} | {r['unheard']} | {back} | {r['log']} | {r['crashes'] or 'none'} | "
                     f"{'-' if not r['started'] else r['low'] if r['low'] is not None else f'**starved** (> {STARVED:.0f})'} | "
                     f"{(r['stopped'] or '**still running**') if r['running'] else '-'} | {result} | {r['note']} |")
    text = "\n".join(lines) + "\n"
    with open(os.path.join(out, "report.md"), "w", encoding="utf-8") as fh:
        fh.write(text)
    return text


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("packages", nargs="*")
    parser.add_argument("--target", choices=("nbt", "evo", "entrynav2"), default="nbt")
    parser.add_argument("--release", help="the manager release (default: the newest cached one)")
    parser.add_argument("--catalog", default=catalog.CATALOG)
    parser.add_argument("--only", default="", help="application ids, comma-separated (catalog names' prefix)")
    parser.add_argument("--without", default="", help="application ids another sweep does, comma-separated")
    parser.add_argument("--checks", default=",".join(CHECKS), help="the checks after the applications (default: all)")
    parser.add_argument("--beside", action="store_true", help="on a second unit of the kind, beside another sweep")
    parser.add_argument("--seconds", type=float, default=15.0, help="how long each application runs")
    parser.add_argument("--out", default=os.path.expanduser("~/.cache/nbt-sim/sweep"))
    parser.add_argument("--cache-root", default=None, help="the image's folder (default: setup's)")
    parser.add_argument("--ssh-port", type=int, default=None, help="this PC's port for it (default: the unit's), beside another one")
    parser.add_argument("--self-test", action="store_true", help="run the manager's self test first")
    parser.add_argument("--no-apps", action="store_true", help="no applications (with --self-test)")
    parser.add_argument("--languages", action="store_true", help="also the manager's pages in every language (needs Gauges)")
    parser.add_argument("--fill", type=int, default=0, metavar="N", help="then N applications installed at once")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(143))  # with the unit

    target = get_target(args.target)
    if not target.phone_ip:
        raise SystemExit(f"app_sweep: target {args.target} has no phone Wi-Fi in the simulator yet")
    wanted = [w for w in args.only.split(",") if w]
    others = tuple(w + "-" for w in args.without.split(",") if w)
    checks = [c for c in args.checks.split(",") if c]
    if set(checks) - set(CHECKS):
        raise SystemExit(f"app_sweep: --checks knows {', '.join(CHECKS)}")
    packages = [] if args.no_apps else [os.path.abspath(p) for p in args.packages] or \
        catalog.packages(args.target, wanted, args.catalog)
    if wanted:
        packages = [p for p in packages if any(os.path.basename(p).startswith(w + "-") for w in wanted)]
    if others:
        packages = [p for p in packages if not os.path.basename(p).startswith(others)]
    release = os.path.abspath(args.release) if args.release else newest_release(args.target)
    if (not packages and not args.self_test) or not release:
        raise SystemExit("app_sweep: nothing to sweep (no packages) or no manager release")
    out = os.path.join(args.out, time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    manager = release_info(release)[1].get("version", "?")

    lock: Optional[object] = None
    if args.target == "nbt":
        path = f"/tmp/user/{os.getuid()}/nbt-qnx-vm.lock"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lock = open(path, "w")
        print(f"app_sweep: waiting for {path}", flush=True)
        fcntl.flock(lock, fcntl.LOCK_EX)
    kwargs = {"cache_root": args.cache_root} if args.cache_root else {}
    sup = SimSupervisor(target, profile="sweep2" if args.beside else "sweep", fresh_overlay=True, headless_gpu=True,
                        ssh_port=args.ssh_port or target.default_ssh_port + (BESIDE if args.beside else 0), **kwargs)
    def after(name: str, check: Callable[[], str]) -> None:
        if name in checks:
            said[name] = one_line(name, check)
            watch.after(name, name in ENDS_KNOWN and known.of_manager(ENDS_KNOWN[name], manager, args.target))

    watch = Watch(lambda: drive.log_end(sup), lambda end: drive.log_since(sup, end))
    rows: list[dict] = []
    tested: tuple[list[str], str] = (["not run"], "self test: not run")
    said: dict[str, str] = {}
    filled = ""
    start_alone(sup)
    try:
        if not wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user,
                            target.default_ssh_password, timeout=300.0):
            raise SystemExit("app_sweep: the guest's SSH did not come up")
        if target.hmi_partition:  # iDrive's partition, where the plugin goes
            ssh_rc(sup, f"mount -uw {target.hmi_partition}")
        linux = target.os == "linux"
        if linux:
            drive.install_release(sup, release)  # and the unit restarted, iDrive up with it
        else:
            rc, text, err = bootstrap_manager(sup, release, release, timeout=300.0)
            if rc or "INSTALLED" not in text:
                raise SystemExit(f"app_sweep: NBT Manager {manager} not installed: {(text + err).strip()[:300]}")
            ssh_rc(sup, f"{LAUNCHER} --refresh-setup", timeout=300.0)
            ssh_rc(sup, f"touch {DEBUG_LOG} && chmod 600 {DEBUG_LOG}")
        ssh_rc(sup, f"cat > {BUSY}", stdin_data=BUSY_SCRIPT)
        base = low_priority_seconds(sup)
        print(f"app_sweep: priority 10 work takes {base} s with no application", flush=True)
        entry = 0
        idrive = drive.has_idrive(sup)
        if target.hmi_partition:
            if not idrive:
                raise SystemExit("app_sweep: this NBT EVO image has no iDrive, where the manager takes the "
                                 "controller: the image setup.sh makes with --firmware is needed")
            # The driver's music, before iDrive starts: in a car it plays already then, and one that
            # comes later takes iDrive to its screen.
            ssh_rc(sup, f"sim-most ctl conn build {MUSIC}")
        if idrive and not linux:
            print("app_sweep: starting iDrive", flush=True)
            entry = start_idrive(sup)
        phone = SimPhone(sup)
        try:
            phone.trust()
            watch.start()
            if args.self_test:
                tested = self_test(sup, phone, out, entry)
                watch.after("self test")
                if packages and not back_to_apps(sup):
                    print("app_sweep: the manager did not come back to its Apps list", flush=True)
            for package in packages:
                print(f"\n== {os.path.basename(package)}", flush=True)
                row = new_row(package)
                try:
                    if idrive and known.of_manager(known.FOCUS, manager, args.target):
                        spare_focus(sup, out)
                    sweep_one(sup, phone, package, args.seconds, out, row, entry)
                except Exception as exc:  # one application's trouble is its row, the sweep goes on
                    row["broke_off"] = True
                    row["note"] = f"{type(exc).__name__}: {exc}"[:120]
                    try:  # the unit's threads then, for whoever reads the report
                        name = row["app"] if row["app"] != "?" else os.path.basename(package)
                        with open(os.path.join(out, f"{name}.threads.txt"), "w", encoding="utf-8") as fh:
                            fh.write(what_runs(sup))
                    except Exception:
                        pass
                    if row["app"] != "?":  # not left running under the next ones
                        try:
                            ended = end_app(sup, phone, row["app"], entry)
                        except Exception:
                            ended = False
                        row["note"] += "; ended by the sweep" if ended else "; could not be ended"
                print(f"  {row}", flush=True)
                watch.after(row["app"] if row["app"] != "?" else row["package"])
                rows.append(row)
            if rows:
                after("left aside", lambda: left_aside(sup, rows, manager))
                after("finger", lambda: finger_behind(sup, phone, rows, manager, entry))
                after("number keys", lambda: number_key(sup, phone, rows, entry))
                after("interruptions", lambda: interrupted(sup, phone, rows, manager, out))
                after("languages", lambda: spoken(sup, phone, rows, args.languages, out))
                after("stall", lambda: stood_still(sup, manager))
                after("slow disk", lambda: disk_slow(sup, manager))
                after("welcome", lambda: back_in_the_car(sup, phone, rows, entry))
            if args.fill:
                filled = one_line("fill", lambda: fill_unit(sup, phone, args.fill, entry, out))
                watch.after("fill")
        finally:
            phone.close()
        log = drive.manager_log(sup)
        with open(os.path.join(out, "manager-debug.log"), "a", encoding="utf-8") as fh:
            fh.write(log)
    finally:
        sup.stop()
    print("\n" + report(rows, manager, args.target, out), flush=True)
    print(f"app_sweep: {out}", flush=True)
    ok, line = apps_summary(rows, args.target)
    summary = [line] if packages else []
    summary.append(watch.verdict())
    ok = ok and not watch.found
    for name in not_checked(said, args.target):
        print(f"NOT CHECKED: {name}: this unit or the applications tried have not what it needs", flush=True)
    for line in filter(None, said.values()):
        summary.append(line)
        ok = ok and "FAILED" not in line
    if args.fill:
        summary.append(filled or "fill: FAILED, not reached")
        ok = ok and filled.startswith("fill: OK")
    if args.self_test:
        with open(os.path.join(out, "report.md"), "a", encoding="utf-8") as fh:
            fh.write(f"\n{tested[1]} (selftest.md)\n")
        summary.append(tested[1])
        ok = ok and not tested[0]
    print("summary: " + "; ".join(summary), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
