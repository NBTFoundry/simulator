#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Every application on one simulated unit, as a driver would try them.

One clean unit with NBT Manager (the newest release in ~/.cache/nbt-sim/releases, or
--release), then for each application package: installed from the phone (Install on the
car), opened with the controller, left running --seconds, its picture, sound, log and
crash reports taken, then left with BACK, held until it goes (at most the 5 s after which the
manager's forced escape stops it). A report (report.md) and the screenshots go to --out.
NBT EVO needs the full image (iDrive, where the manager takes the controller): the manager is
opened from its entry in Media/Radio.

  tools/app_sweep.py [--target nbt] [--only doom,gauges] [--seconds 15] [--self-test] [packages...]

--self-test first runs the manager's self test on the clean unit (host/nbtsim/selftest.py:
started from the phone, answered with the controller), its report in selftest.md; --no-apps
runs it alone.

--fill N then copies the smallest application until N are installed and says what the manager's
menu costs with them (host/nbtsim/fill.py; the manager takes 64, 16 up to 0.51).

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
played, gave the driver's source back and starved nothing, and the self test (when run) passed
all but what the simulator cannot give. A problem listed in host/nbtsim/known-problems.json is
shown and does not count.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from typing import Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from nbtsim.manager import LAUNCHER, bootstrap_manager, newest_release, release_info, ssh_rc  # noqa: E402
from nbtsim.phone import SimPhone, ctl, install_package, wait_for  # noqa: E402
from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim import fill, known, selftest  # noqa: E402
from nbtsim.ssh_util import wait_for_ssh  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402

CATALOG = "https://nbtfoundry.github.io/catalog.json"
APPS = os.path.expanduser("~/.cache/nbt-sim/apps/catalog")
PLATFORMS = {"nbt": "qnx6.5-x86", "evo": "qnx6.5-armle-v7"}


def catalog_packages(url: str, platform: str, only: list[str]) -> list[str]:
    """The newest release's package of each application the catalog lists for the platform."""
    with urllib.request.urlopen(url, timeout=30) as response:
        catalog = json.load(response)
    apps = catalog.get("platforms", {}).get(platform, {}).get("apps") if platform != "qnx6.5-armle-v7" else None
    apps = apps if apps is not None else catalog["apps"]
    os.makedirs(APPS, exist_ok=True)
    paths = []
    for app in apps:
        if app["id"] == "manager" or not app.get("releases") or (only and app["id"] not in only):
            continue
        files = [f for f in app["releases"][0]["files"] if f["name"].endswith(".nbt")]
        if not files:
            continue
        f = files[0]
        path = os.path.join(APPS, f["name"])
        if not (os.path.exists(path) and hashlib.sha256(open(path, "rb").read()).hexdigest() == f["sha256"]):
            print(f"downloading {f['name']}", flush=True)
            with urllib.request.urlopen(f["url"], timeout=300) as response:
                data = response.read()
            if hashlib.sha256(data).hexdigest() != f["sha256"]:
                raise SystemExit(f"{f['name']}: SHA-256 differs from the catalog's")
            with open(path + ".part", "wb") as out:
                out.write(data)
            os.replace(path + ".part", path)
        paths.append(path)
    return paths


def loud_frames(sup: SimSupervisor) -> int:
    """Sound so far, as frames louder than 64."""
    if sup.target.qemu_sound:
        from verify_nbt import wav_tone

        return wav_tone(os.path.join(sup.run_dir, "sound.wav"))[1]
    return int(sup.gpu.audio().get("loud_frames", 0)) if sup.gpu else 0


MUSIC = "0xc7"  # the driver's source: Bluetooth audio
STATUS_LOUD = re.compile(r"loud (\d+) heard (\d+) not")


def unheard_frames(sup: SimSupervisor) -> int:
    """Loud frames played so far into an input whose audio connection was not built (NBT EVO)."""
    if sup.target.qemu_sound:
        return 0
    return sum(int(n) for _, n in STATUS_LOUD.findall(ssh_rc(sup, "sim-ioamp status", timeout=60.0)[1]))


def connections(sup: SimSupervisor) -> list[str]:
    return [line.split()[0] for line in ssh_rc(sup, "sim-most ctl conn list", timeout=60.0)[1].splitlines() if line]


def source_back(sup: SimSupervisor) -> Optional[bool]:
    """Whether the car plays the driver's music again and nothing of ours is left built (None:
    no audio connections on this unit). The manager's mixer closes 3 s after the last sound."""
    if sup.target.qemu_sound:
        return None
    return wait_for(lambda: sorted(connections(sup)) == sorted(["0x1c1", MUSIC]), 15.0)


def gui_live(sup: SimSupervisor) -> bool:
    return ssh_rc(sup, "test -e /dev/shmem/nbt-manager-gui-live")[0] == 0


CONTEXT = re.compile(r"StateID=(\d+), FocusIndex=(\d+), ListIndex=(\d+)")
DEBUG_LOG = "/var/opt/nbt-manager/manager/debug.log"
SCREEN = re.compile(r"gui\[\d+\] screen \S+ -> ([^\s:]+)")  # its lines on what it shows


def context(sup: SimSupervisor) -> Optional[tuple[int, ...]]:
    """iDrive's screen (state) and focus, as its stand-in MOST service last saw them (NBT EVO)."""
    found = CONTEXT.search(ssh_rc(sup, "cat /tmp/hmi-context", timeout=60.0)[1])
    return tuple(int(x) for x in found.groups()) if found else None


def start_idrive(sup: SimSupervisor) -> int:
    """NBT EVO: iDrive started with the manager's plugin and shim, as the unit starts it; the
    focus id of the manager's entry in Media/Radio."""
    ssh_rc(sup, f"umask 077; : > {DEBUG_LOG}; rm -f /tmp/hmi.log; "
                "( ( exec </dev/null >/tmp/hmi.log 2>&1; sim-hmi; echo rc=$? ) & ); echo STARTED")

    def ready() -> bool:
        if "rc=" in ssh_rc(sup, "cat /tmp/hmi.log", timeout=60.0)[1]:
            raise SystemExit("app_sweep: iDrive stopped while starting (/tmp/hmi.log)")
        ctx = context(sup)
        return bool(ctx and ctx[0] == 3 and "shim loaded" in ssh_rc(sup, f"cat {DEBUG_LOG}", timeout=60.0)[1])

    if not wait_for(ready, 480.0, 5.0):
        raise SystemExit("app_sweep: iDrive's main menu with the manager's shim did not come up")
    time.sleep(15.0)  # its applications finish starting
    trace = ssh_rc(sup, "cat /tmp/hmi-trace.log", timeout=300.0)[1]
    fid = re.search(r"Assigned new FID (\d+) for <app 'NbtManager', RemoteId: 1>", trace)
    if not fid:
        raise SystemExit("app_sweep: iDrive did not list the manager's entry")
    return int(fid.group(1))


ENTRY_SEARCH = 180.0  # an application that still holds iDrive takes the knob: do not turn for long


def show_manager(sup: SimSupervisor, entry: int = 0) -> None:
    """The manager on the screen, as iDrive's entry opens it (NBT EVO: from Media/Radio with the
    controller, `entry` its focus id; NBT: the plugin's signal)."""
    from verify_nbt import hmi_signal, start_gui, stop_gui

    if not entry:
        if not gui_live(sup):
            stop_gui(sup)
            start_gui(sup)
        hmi_signal(sup, b"1 show\n")
        time.sleep(2.0)
        return
    if gui_live(sup):
        return
    for _ in range(3):  # Media/Radio: the main menu's first tile
        if (context(sup) or (0,))[0] == 20:
            break
        ctl(sup, "push")
        wait_for(lambda: (context(sup) or (0,))[0] == 20, 20.0)

    def on_entry() -> bool:
        step, still, end = 1, 0, time.monotonic() + ENTRY_SEARCH
        while time.monotonic() < end:
            ctx = context(sup)
            if ctx and ctx[0] == 20 and ctx[1] == entry:
                return True
            ctl(sup, f"turn {step}")
            still = 0 if wait_for(lambda: context(sup) != ctx, 10.0, 1.0) else still + 1
            if still == 2:  # an end of the list (one turn may be lost): the other way
                step, still = -step, 0
            time.sleep(0.5)  # the focus settles
        return False

    if not on_entry():
        raise RuntimeError(f"the knob did not reach the manager's entry {entry} (iDrive at {context(sup)})")
    for _ in range(3):  # a press while iDrive still settles (an application just ended) is lost
        ctl(sup, "push")
        if wait_for(lambda: gui_live(sup), 30.0):
            break
        if not on_entry():
            break
    else:
        raise RuntimeError(f"the manager did not open from iDrive's entry (iDrive at {context(sup)})")
    if not gui_live(sup):
        raise RuntimeError(f"the manager did not open from iDrive's entry (iDrive at {context(sup)})")
    time.sleep(5.0)


def crashes(phone: SimPhone, app: str) -> list[str]:
    _, data = phone.request("POST", "/v1/crashes", f"{app}\n".encode())
    return [line for line in data.decode("utf-8", "replace").splitlines()[1:] if line]


def new_row(package: str) -> dict:
    return {"package": os.path.basename(package), "app": "?", "installed": False, "started": False,
            "running": False, "picture": False, "sound": 0, "unheard": 0, "source_back": None, "log": 0, "crashes": 0, "low": None, "stopped": "",
            "broke_off": False,
            "note": ""}


# A fixed amount of shell work, timed at priority 10 (the unit's default, below applications and
# iDrive): an application that keeps the CPU at its own priority starves it.
BUSY = "/tmp/sweep-busy.sh"
BUSY_SCRIPT = b"i=0\nwhile test $i -lt 3000\ndo i=$((i+1))\ndone\n"
STARVED = 20.0


def low_priority_seconds(sup: SimSupervisor) -> Optional[float]:
    """How long the work takes at priority 10 now (None: not done in STARVED seconds)."""
    start = time.monotonic()
    try:
        rc = ssh_rc(sup, f"on -p 10 sh {BUSY}", timeout=STARVED)[0]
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

    ctl(sup, "key back down")
    start = time.monotonic()
    try:
        while time.monotonic() - start < 6.5:
            if running() is False:
                break
            time.sleep(0.3)
    finally:
        ctl(sup, "key back up")
    held = time.monotonic() - start
    if held >= 4.5:
        time.sleep(2.0)
        show_manager(sup, entry)  # the forced escape closed it
    if wait_for(lambda: running() is False, 15.0):
        return "BACK" if held < 4.5 else "BACK held 5 s"
    return ""


def end_app(sup: SimSupervisor, phone: SimPhone, app: str, entry: int) -> bool:
    """An application the escape left running (it holds iDrive itself, as Android Auto does):
    its processes ended from the shell, as no driver can, so the next one starts clean."""

    def pids() -> list[str]:  # not from the manager, which may be closed
        listing = ssh_rc(sup, "pidin -f a arg", timeout=60.0)[1]
        return [line.split()[0] for line in listing.splitlines()
                if f"/apps/{app}/" in line and line.split()[0].isdigit()]

    for signal, seconds in (("TERM", 20.0), ("KILL", 10.0)):
        left = pids()
        if left:
            ssh_rc(sup, f"kill -{signal} " + " ".join(left))
            wait_for(lambda: not pids(), seconds, 1.0)
    show_manager(sup, entry)
    return wait_for(lambda: not phone.apps().get(app, ("", False))[1], 10.0)


def sweep_one(sup: SimSupervisor, phone: SimPhone, package: str, seconds: float, out: str, row: dict,
              entry: int) -> None:
    show_manager(sup, entry)
    menu = sup.gpu.screenshot(os.path.join(out, "menu.png"))
    menu_bytes = open(menu["path"], "rb").read()
    before = phone.apps()
    result = install_package(phone, package, log=lambda text: print(f"  {text}", flush=True),
                             shown=lambda: shown_screen(sup) == "review")
    row["installed"] = result[1:2] == ["installed"]
    added = sorted(set(phone.apps()) - set(before))
    if not row["installed"] or len(added) != 1:
        row["note"] = " ".join(result[1:]) or "not installed"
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
        show_manager(sup, entry)
        loud = loud_frames(sup)
        rows = selftest.run(phone, log=lambda text: print(f"  {text}", flush=True))
    except Exception as exc:
        problems = [f"{type(exc).__name__}: {exc}"[:200]]
        try:
            sup.gpu.screenshot(os.path.join(out, "selftest-failed.png"))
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
    if sound <= 0 and selftest.ran(rows):  # the module's rising tone
        problems.append("no sound from the tone (loud frames)")
    summary = (f"self test: {sum(r[1] == 'p' for r in rows)} passed, {sum(r[1] == 'f' for r in rows)} failed, "
               f"{sum(r[1] == 's' for r in rows)} skipped; tone {sound} loud frames; "
               + ("as expected in the simulator" if not problems else "**not as expected**: " + "; ".join(problems)))
    with open(os.path.join(out, "selftest.md"), "w", encoding="utf-8") as fh:
        fh.write(selftest.markdown(rows, version, sup.target.id) + "\n" + summary + "\n")
    print(f"  {summary}", flush=True)
    return problems, summary


def fill_unit(sup: SimSupervisor, phone: SimPhone, count: int, entry: int, out: str) -> str:
    """--fill: the menu with the applications there are, then with `count`; one line on both."""
    show_manager(sup, entry)
    have, (idle, turning) = sorted(phone.apps()), fill.menu_cost(sup)
    print(f"  menu with {len(have)}: left alone {idle}, turning {turning} (% of a CPU)", flush=True)
    ctl(sup, "key back")  # closed, and opened on the new list
    wait_for(lambda: not gui_live(sup), 20.0)
    small = fill.fill(sup, have, count)  # the phone is answered while the manager is open
    started = time.monotonic()
    show_manager(sup, entry)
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


def shown_screen(sup: SimSupervisor) -> str:
    """The manager's screen, as its log says ("" before the first change)."""
    found = SCREEN.findall(ssh_rc(sup, f"cat {DEBUG_LOG}", timeout=60.0)[1])
    return found[-1] if found else ""


def back_to_apps(sup: SimSupervisor) -> bool:
    """The manager's Apps list on the screen again after the self test's results, where an uploaded
    package's review does not show: BACK until its log says so (one more would close it)."""
    for _ in range(5):
        here = shown_screen(sup) or "apps"
        if here == "apps":
            return True
        ctl(sup, "key back")
        wait_for(lambda: shown_screen(sup) != here, 5.0, 0.5)
    return shown_screen(sup) == "apps"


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
                           [f"known problem not seen: {p}" for p in gone]) or "pass"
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
    parser.add_argument("--target", choices=("nbt", "evo"), default="nbt")
    parser.add_argument("--release", help="the manager release (default: the newest cached one)")
    parser.add_argument("--catalog", default=CATALOG)
    parser.add_argument("--only", default="", help="application ids, comma-separated (catalog names' prefix)")
    parser.add_argument("--seconds", type=float, default=15.0, help="how long each application runs")
    parser.add_argument("--out", default=os.path.expanduser("~/.cache/nbt-sim/sweep"))
    parser.add_argument("--cache-root", default=None, help="the image's folder (default: setup's)")
    parser.add_argument("--self-test", action="store_true", help="run the manager's self test first")
    parser.add_argument("--no-apps", action="store_true", help="no applications (with --self-test)")
    parser.add_argument("--fill", type=int, default=0, metavar="N", help="then N applications installed at once")
    args = parser.parse_args()

    target = get_target(args.target)
    if not target.phone_ip:
        raise SystemExit(f"app_sweep: target {args.target} has no phone Wi-Fi in the simulator yet")
    wanted = [w for w in args.only.split(",") if w]
    packages = [] if args.no_apps else [os.path.abspath(p) for p in args.packages] or \
        catalog_packages(args.catalog, PLATFORMS[args.target], wanted)
    if wanted:
        packages = [p for p in packages if any(os.path.basename(p).startswith(w + "-") for w in wanted)]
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
    sup = SimSupervisor(target, profile="sweep", fresh_overlay=True, headless_gpu=True, **kwargs)
    rows: list[dict] = []
    tested: tuple[list[str], str] = (["not run"], "self test: not run")
    filled = ""
    sup.start()
    try:
        if not wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user,
                            target.default_ssh_password, timeout=300.0):
            raise SystemExit("app_sweep: the guest's SSH did not come up")
        if target.hmi_partition:  # iDrive's partition, where the plugin goes
            ssh_rc(sup, f"mount -uw {target.hmi_partition}")
        rc, text, err = bootstrap_manager(sup, release, release, timeout=300.0)
        if rc or "INSTALLED" not in text:
            raise SystemExit(f"app_sweep: NBT Manager {manager} not installed: {(text + err).strip()[:300]}")
        ssh_rc(sup, f"{LAUNCHER} --refresh-setup", timeout=300.0)
        ssh_rc(sup, f"touch {DEBUG_LOG} && chmod 600 {DEBUG_LOG}")
        # The sweep's own way in (sshd from inetd) above the applications' priorities, so that one
        # keeping the CPU cannot lock it out; the priority 10 work above shows that one instead.
        ssh_rc(sup, "slay inetd; on -p 30 /bin/inetd")
        ssh_rc(sup, f"cat > {BUSY}", stdin_data=BUSY_SCRIPT)
        base = low_priority_seconds(sup)
        print(f"app_sweep: priority 10 work takes {base} s with no application", flush=True)
        entry = 0
        if target.hmi_partition:
            if ssh_rc(sup, "test -x /opt/hmi/bin/HmiMain3D")[0] != 0:
                raise SystemExit("app_sweep: this NBT EVO image has no iDrive, where the manager takes the "
                                 "controller: the image setup.sh makes with --firmware is needed")
            # The driver's music, before iDrive starts: in a car it plays already then, and one that
            # comes later takes iDrive to its screen.
            ssh_rc(sup, f"sim-most ctl conn build {MUSIC}")
            print("app_sweep: starting iDrive (minutes)", flush=True)
            entry = start_idrive(sup)
        phone = SimPhone(sup)
        try:
            phone.trust()
            if args.self_test:
                tested = self_test(sup, phone, out, entry)
                if packages and not back_to_apps(sup):
                    print("app_sweep: the manager did not come back to its Apps list", flush=True)
            for package in packages:
                print(f"\n== {os.path.basename(package)}", flush=True)
                row = new_row(package)
                try:
                    sweep_one(sup, phone, package, args.seconds, out, row, entry)
                except Exception as exc:  # one application's trouble is its row, the sweep goes on
                    row["broke_off"] = True
                    row["note"] = f"{type(exc).__name__}: {exc}"[:120]
                    try:  # the unit's threads then, for whoever reads the report
                        name = row["app"] if row["app"] != "?" else os.path.basename(package)
                        with open(os.path.join(out, f"{name}.threads.txt"), "w", encoding="utf-8") as fh:
                            listing = ssh_rc(sup, "pidin -f anpJB; pidin -f a arg", timeout=60.0)[1]
                            fh.write(listing)
                            # The manager's processes' registers: where a hung one waits.
                            pids = sorted({l.split()[0] for l in listing.splitlines()
                                           if "/nbt-manager/" in l and l.split()[0].isdigit()})
                            for pid in pids:
                                fh.write(f"\n== {pid}\n")
                                fh.write(ssh_rc(sup, f"pidin -p {pid} regs", timeout=60.0)[1])
                            # Who has the CPU: times twice, 10 s apart.
                            for _ in range(2):
                                fh.write("\n== times\n")
                                fh.write(ssh_rc(sup, "pidin times", timeout=60.0)[1])
                                time.sleep(10.0)
                    except Exception:
                        pass
                    if row["app"] != "?":  # not left running under the next ones
                        try:
                            ended = end_app(sup, phone, row["app"], entry)
                        except Exception:
                            ended = False
                        row["note"] += "; ended by the sweep" if ended else "; could not be ended"
                print(f"  {row}", flush=True)
                rows.append(row)
            if args.fill:
                filled = fill_unit(sup, phone, args.fill, entry, out)
        finally:
            phone.close()
        log = ssh_rc(sup, f"cat {DEBUG_LOG}", timeout=60.0)[1]
        with open(os.path.join(out, "manager-debug.log"), "w", encoding="utf-8") as fh:
            fh.write(log)
    finally:
        sup.stop()
    print("\n" + report(rows, manager, args.target, out), flush=True)
    print(f"app_sweep: {out}", flush=True)
    ok, line = apps_summary(rows, args.target)
    summary = [line] if packages else []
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
