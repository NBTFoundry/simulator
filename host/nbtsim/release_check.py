# SPDX-License-Identifier: MPL-2.0
"""`nbt-sim release-check`: everything the simulator checks before an NBT Manager release, on
every unit, the units side by side (their ports and caches differ), with one report.

The releases: a build of a manager checkout's HEAD (default ../manager, as
tools/manager_gate.py builds it), a published version (--version), or files
(--evo-release, --nbt-release, --entrynav2-release). Then for each unit:

  gate        NBT EVO: tests/verify_manager.py (installed, opened from iDrive's menu with the
              controller, closed); NBT: tests/verify_nbt.py (under the QEMU lock);
              EntryNav2: tests/verify_entrynav2_manager.py
  self test   the manager's self test, started from the phone (tools/app_sweep.py --self-test)
  apps        every catalog application installed, opened and left (the same sweep; --no-apps
              leaves them out, --only picks some), then 64 of them at once (--fill); on the
              EntryNav2, whose screen is the narrowest, the manager's pages in every language too
  guard       NBT EVO: tests/verify_start_guard.py: iDrive crashed several times in a row soon
              after its start does not restart the unit for ever
  update      tests/verify_update.py: the manager most owners have, with an application, settings
              and a paired phone, gets the release from that phone; nothing may be lost

--record writes the pass into the manager checkout (release/simulator-check.txt, its
tools/simulator_check.py): its release workflow signs nothing without it, nor after a source
changed. Only for a full check of the checkout's HEAD, committed, with ../sdk at its sdk.ref, by a
simulator that is committed and pushed: the record names its commit and the digest of its known
problems, and every step that passed only when done again, with how it failed at first. A step
that left something out ("SKIPPED", "NOT CHECKED" in its log) has then failed.

--targets leaves units out. A build for the EntryNav2 needs NBT_TOOLCHAIN.

--again <out> goes on with a check that failed, for a failure that is not the manager's: the same
releases and the same checks (<out>/simulator), only what did not pass. One pass after a failure
says little, so it has to pass three times in a row (a sweep, which is long: twice). A manager or a
check that was changed since needs a new check.

Report, logs and pictures in --out (default ~/.cache/nbt-sim/release-check/<time>/); exit 0
when every step passed; an application's known problem (known-problems.json) is named there and
does not fail it. NBT EVO needs the full image (~/.cache/nbt-sim-full, README).

It runs from a copy of the checks (<out>/simulator), so the checkout may move meanwhile; a second
one waits for the first."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from . import interrupt, paths
from .manager import fetch_release, release_info

ROOT = paths.ROOT
NAMES = {"evo": "NBT EVO", "nbt": "NBT", "entrynav2": "EntryNav2"}
# The two emulated units (ARM) are slow: their sweep goes to two units each. One has the applications
# the checks after them need, with those checks; the other has the rest one by one, and on the
# EntryNav2 the manager's pages in every language (which need Gauges).
AFTER = {"evo": ["--only", "doom,gauges,drive-view", "--checks",
                 "left aside,finger,number keys,interruptions,languages,stall,slow disk"],
         "entrynav2": ["--only", "doom,gauges", "--checks",
                       "left aside,finger,number keys,interruptions,stall,slow disk,welcome"]}
APPS = {"evo": ["--without", "doom,gauges,drive-view", "--checks", "welcome"],
        "entrynav2": ["--without", "doom", "--checks", "languages", "--languages"]}
LOCK = f"/tmp/user/{os.getuid()}/nbt-qnx-vm.lock"


def _manager_gate():
    spec = importlib.util.spec_from_file_location("manager_gate", os.path.join(ROOT, "tools", "manager_gate.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def releases(args: argparse.Namespace, targets: list[str]) -> dict[str, str]:
    """The release to check on each unit."""
    given = {"evo": args.evo_release, "nbt": args.nbt_release, "entrynav2": args.entrynav2_release}
    found: dict[str, str] = {}
    for target in targets:
        if given[target]:
            found[target] = os.path.abspath(given[target])
        elif args.version:
            print(f"release-check: fetching {args.version} for {target}", flush=True)
            found[target] = fetch_release(args.version, target)
        else:
            found[target] = _manager_gate().build(os.path.abspath(args.manager), target)
    return found


def frozen(out: str) -> str:
    """The checks as they are now, in <out>/simulator: the checkout may move while they run, and each step,
    file and module is read only when its turn comes. What is not a check is linked."""
    copy = os.path.join(out, "simulator")
    os.makedirs(copy)
    for name in os.listdir(ROOT):
        if name in ("host", "tests", "tools"):
            shutil.copytree(os.path.join(ROOT, name), os.path.join(copy, name), ignore=shutil.ignore_patterns("__pycache__"))
        elif name != ".git":
            os.symlink(os.path.join(ROOT, name), os.path.join(copy, name))
    return copy


def sha256(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


SAME = ("targets", "only", "no_apps", "seconds", "evo_cache")  # what the earlier check was asked for


def keep(out: str, args: argparse.Namespace, found: dict[str, str], sources: str,
         results: list[tuple[str, bool, float, str]], checker: tuple[str, str] = ("", "")) -> None:
    """What --again goes on from."""
    with open(os.path.join(out, "check.json"), "w", encoding="utf-8") as fh:
        json.dump({"asked": {name: getattr(args, name) for name in SAME}, "sources": sources, "steps": results,
                   "simulator": list(checker),
                   "releases": {target: [path, sha256(path)] for target, path in found.items()}}, fh, indent=1)


def earlier(out: str) -> dict:
    """The check in `out`, or an exit when it cannot be gone on with."""
    path = os.path.join(out, "check.json")
    if not os.path.exists(path) or not os.path.isdir(os.path.join(out, "simulator")):
        raise SystemExit(f"release-check: no finished check in {out}")
    with open(path, encoding="utf-8") as fh:
        found = json.load(fh)
    for target, (release, digest) in found["releases"].items():
        if not os.path.exists(release) or sha256(release) != digest:
            raise SystemExit(f"release-check: {release} is not the release that was checked: a new check")
    if all(passed for _, passed, _, _ in found["steps"]):
        raise SystemExit(f"release-check: everything in {out} passed")
    return found


# How a check says that it did not look: a line of its own, or the end of its summary.
LEFT_OUT = re.compile(r"^\s*(?:summary: )?(?:SKIP(?:PED)?\b|NOT CHECKED\b|not checked:)|; not checked:")


def left_out(log: str) -> str:
    """What the step did not check, "" when nothing: its log's first line that says so."""
    with open(log, encoding="utf-8", errors="replace") as fh:
        return next((" ".join(line.split())[:200] for line in fh if LEFT_OUT.search(line)), "")


def again(name: str, command: list[str], env: dict[str, str], out: str,
          strict: bool = False) -> tuple[str, bool, float, str]:
    """A step that failed: it passes when it does so several times in a row."""
    times, first = (2 if name.endswith(("-sweep", "-apps")) else 3), 1
    while os.path.exists(os.path.join(out, f"{name}-again{first}.log")):
        first += 1
    total = 0.0
    for n in range(first, first + times):
        _, passed, minutes, log = step(f"{name}-again{n}", command, env, out, strict)
        total += minutes
        if not passed:
            break
    return name, passed, total, log


def step(name: str, command: list[str], env: dict[str, str], out: str,
         strict: bool = False) -> tuple[str, bool, float, str]:
    """One step, its output in <out>/<name>.log: (name, passed, minutes, log). `strict`: one that left
    something out has not passed."""
    log = os.path.join(out, f"{name}.log")
    # Its temporary files on the cache's disk: /tmp is often memory, small and shared with everything
    # else that runs, and was full in the middle of a check. A short path: sockets go there too.
    env = dict(env, TMPDIR=os.path.join(paths.CACHE_ROOT, "tmp"))
    os.makedirs(env["TMPDIR"], exist_ok=True)
    print(f"release-check: {name} (log {log})", flush=True)
    start = time.monotonic()
    with open(log, "w", encoding="utf-8") as fh:
        rc = subprocess.run(command, env=env, cwd=os.path.join(out, "simulator"), stdout=fh, stderr=subprocess.STDOUT).returncode
    minutes = (time.monotonic() - start) / 60.0
    passed = rc == 0 and not (strict and left_out(log))
    print(f"release-check: {name} {'passed' if passed else 'FAILED'} ({minutes:.1f} min)", flush=True)
    return name, passed, minutes, log


def passed_before(row: tuple[str, bool, float, str], strict: bool) -> bool:
    """Whether a step of the check gone on with (--again) stands; it may have run without --record."""
    return row[1] and not (strict and left_out(row[3]))


def last_line(log: str, *marks: str) -> str:
    """The step's own summary from its log: the last line with one of the marks."""
    found = ""
    for line in open(log, encoding="utf-8", errors="replace"):
        if any(mark in line for mark in marks):
            found = line.strip()
    return found[:400]


def git(folder: str, *args: str) -> str:
    return subprocess.run(["git", "-C", folder, *args], check=True, capture_output=True, text=True).stdout.strip()


KNOWN = os.path.join("host", "nbtsim", "known-problems.json")  # what a sweep lets through


def simulator(root: str, record: bool) -> tuple[str, str]:
    """The simulator that checks: its commit and the digest of its known problems ("" outside a checkout).
    To be recorded, an exit unless it is committed and on origin's main: a release names what checked it."""
    known = sha256(os.path.join(root, KNOWN))
    inside = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    if inside.returncode:
        if record:
            raise SystemExit(f"release-check: --record needs the simulator in its git checkout ({root})")
        return "", known
    if not record:
        return inside.stdout.strip(), known
    if git(root, "status", "--porcelain", "--untracked-files=no"):
        raise SystemExit(f"release-check: --record needs the simulator ({root}) committed")
    if subprocess.run(["git", "-C", root, "merge-base", "--is-ancestor", "HEAD", "origin/main"],
                      capture_output=True, check=False).returncode:
        raise SystemExit(f"release-check: --record needs the simulator's commit on origin/main: push {root}")
    return inside.stdout.strip(), known


def first_failures(out: str, results: list[tuple[str, bool, float, str]]) -> list[str]:
    """One line for each step that passed only when done again: all its runs, and how the first one ended."""
    lines = []
    for name, passed, _, log in results:
        if passed and "-again" in os.path.basename(log):
            runs = 1 + sum(1 for entry in os.listdir(out) if entry.startswith(f"{name}-again") and entry.endswith(".log"))
            first = summary_of(os.path.join(out, f"{name}.log")) or "no summary"
            lines.append(f"- Again: {name}: {runs} runs, at first: {first}")
    return lines


def summary_of(log: str) -> str:
    """A step's own last word, on one line."""
    found = last_line(log, "summary: ").removeprefix("summary: ") or last_line(
        log, "ALL ", " passed in ", "self test:", "FAIL", "Error", "SystemExit")
    return " ".join(found.replace("|", "/").split())


def recordable(args: argparse.Namespace, targets: list[str]) -> str:
    """The digest of the sources to check, or an exit: what is recorded must be all that a release holds."""
    if args.version or args.evo_release or args.nbt_release or args.entrynav2_release:
        raise SystemExit("release-check: --record is for a build of the checkout, not a given release")
    if set(targets) != set(NAMES) or args.no_apps or args.only:
        raise SystemExit("release-check: --record needs every unit and every application")
    manager = os.path.abspath(args.manager)
    sdk = os.path.join(os.path.dirname(manager), "sdk")
    for folder in (manager, sdk):
        if git(folder, "status", "--porcelain", "--untracked-files=no"):
            raise SystemExit(f"release-check: --record needs {folder} committed")
    with open(os.path.join(manager, "sdk.ref"), encoding="utf-8") as fh:
        ref = fh.read().strip()
    if git(sdk, "rev-parse", "HEAD") != ref:
        raise SystemExit(f"release-check: {sdk} is not at the manager's sdk.ref ({ref[:12]})")
    return subprocess.run([sys.executable, os.path.join(manager, "tools", "simulator_check.py"), "digest"],
                          check=True, capture_output=True, text=True).stdout.strip()


def old_image(target: str, folder: str) -> None:
    """An exit when the unit's image is not of this simulator: its programs do not know all a check asks."""
    if not paths.image_is_current(folder):
        raise SystemExit(f"release-check: the image of {NAMES[target]} ({folder}) is not of this version of the "
                         f"simulator. Update it: nbt-sim init --target {target} --skip-qcow2, or ./setup.sh")


def run(args: argparse.Namespace) -> int:
    before = {}
    if args.again:
        if args.out or args.version or args.evo_release or args.nbt_release or args.entrynav2_release:
            raise SystemExit("release-check: --again takes the releases and the folder of the earlier check")
        args.out = os.path.abspath(args.again)
        before = earlier(args.out)
        vars(args).update(before["asked"])
    targets = [t for t in args.targets.split(",") if t]
    for target in targets:
        if target not in NAMES:
            raise SystemExit(f"release-check: unknown target {target}")
    sources = recordable(args, targets) if args.record else ""
    checker = simulator(ROOT, args.record)
    if before and args.record and sources != before["sources"]:
        raise SystemExit("release-check: the manager is not the one that was checked: a new check")
    full = os.path.abspath(os.path.expanduser(args.evo_cache))
    if "evo" in targets and not os.path.isdir(os.path.join(full, "evo")):
        raise SystemExit(f"release-check: NBT EVO needs the full image in {full} (README, iDrive's full image)")
    given = {"evo": args.evo_release, "nbt": args.nbt_release, "entrynav2": args.entrynav2_release}
    if not args.version and not before:
        _manager_gate().check_settings([t for t in targets if not given[t]])
    if args.record and not paths.has_idrive(os.path.join(paths.CACHE_ROOT, "nbt")):
        raise SystemExit("release-check: --record needs iDrive in the image of NBT (README)")
    for target in targets:
        old_image(target, os.path.join(full if target == "evo" else paths.CACHE_ROOT, target))
    out = os.path.abspath(args.out or os.path.join(paths.CACHE_ROOT, "release-check", time.strftime("%Y%m%d-%H%M%S")))
    os.makedirs(out, exist_ok=True)
    if not before and os.path.exists(os.path.join(out, "simulator")):
        raise SystemExit(f"release-check: {out} has a check already: another --out")
    turn = open(os.path.join(paths.CACHE_ROOT, "release-check.lock"), "w")  # held until the end
    try:
        fcntl.flock(turn, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("release-check: another one runs (the same units and ports); waiting until it is done", flush=True)
        fcntl.flock(turn, fcntl.LOCK_EX)
    if before:
        found = {target: path for target, (path, _) in before["releases"].items()}
        # The checks that run are the earlier check's copy: its simulator is the one to name.
        checker = tuple(before.get("simulator") or ("", ""))
    else:
        checker = simulator(ROOT, args.record)  # as copied now: the wait for another check is over
        frozen(out)
        found = releases(args, targets)
    versions = {release_info(path)[1].get("version", "?") for path in found.values()}
    if not (args.version or args.evo_release or args.nbt_release or args.entrynav2_release) and len(versions) > 1:
        raise SystemExit(f"release-check: the checkout moved between the builds ({', '.join(sorted(versions))}): "
                         "run it again")
    py = sys.executable
    done = {row[0]: tuple(row) for row in before.get("steps", [])}

    def one(name: str, command: list[str], env: dict[str, str]) -> tuple[str, bool, float, str]:
        if name not in done:
            return step(name, command, env, out, args.record)
        return done[name] if passed_before(done[name], args.record) else again(name, command, env, out, args.record)

    def check_unit(target: str) -> list[tuple[str, bool, float, str]]:
        release = found[target]
        env = dict(os.environ, NBT_SIM_SAVE_SHOTS=os.path.join(out, f"{target}-gate"))
        if target == "entrynav2":
            env.update(NBT_SIM_ENTRYNAV2_RELEASE=release, NBT_SIM_CACHE=paths.CACHE_ROOT)
            if found.get("evo"):
                env["NBT_SIM_EVO_RELEASE"] = found["evo"]  # for the check that EntryNav2 refuses it
            gate = [py, "tests/verify_entrynav2_manager.py"]
        elif target == "evo":
            env.update(NBT_SIM_EVO_RELEASE=release, NBT_SIM_CACHE=full)
            gate = [py, "tests/verify_manager.py"]
        else:
            env.update(NBT_SIM_X86_RELEASE=release, NBT_SIM_CACHE=paths.CACHE_ROOT)
            if found.get("evo"):
                env["NBT_SIM_EVO_RELEASE"] = found["evo"]  # for the check that NBT refuses it
            os.makedirs(os.path.dirname(LOCK), exist_ok=True)
            gate = ["flock", LOCK, py, "tests/verify_nbt.py"]
        results = [one(f"{target}-gate", gate, env)]
        if target == "nbt" and paths.has_idrive(os.path.join(paths.CACHE_ROOT, "nbt")):
            results.append(one("nbt-idrive", ["flock", LOCK, py, "tests/verify_nbt_idrive.py"],
                               dict(env, NBT_SIM_SAVE_SHOTS=os.path.join(out, "nbt-idrive"))))
        sweep = [py, "tools/app_sweep.py", "--target", target, "--release", release, "--self-test",
                 "--out", os.path.join(out, f"{target}-sweep"), "--seconds", str(args.seconds)]
        if target == "evo":
            sweep += ["--cache-root", full]
        if args.no_apps:
            sweep.append("--no-apps")
        else:
            sweep += ["--fill", "64"] + (["--only", args.only] if args.only else [])
            if target == "entrynav2" and not split(target) and (not args.only or interrupt.GAUGES in args.only.split(",")):
                sweep.append("--languages")
        return results + [one(f"{target}-sweep", sweep + (AFTER[target] if split(target) else []), dict(os.environ))]

    def split(target: str) -> bool:
        return target in AFTER and not args.no_apps and not args.only

    def check_apps(target: str) -> list[tuple[str, bool, float, str]]:
        """The other part of the sweep, on a second unit of the kind."""
        if not split(target):
            return []
        command = [py, "tools/app_sweep.py", "--target", target, "--release", found[target], "--beside", *APPS[target],
                   "--out", os.path.join(out, f"{target}-apps"), "--seconds", str(args.seconds),
                   *(["--cache-root", full] if target == "evo" else [])]
        return [one(f"{target}-apps", command, dict(os.environ))]

    def check_update(target: str) -> list[tuple[str, bool, float, str]]:
        """Beside the unit's other steps, on a unit of its own (NBT: when the lock is free)."""
        command = [*(["flock", LOCK] if target == "nbt" else []), py, "tests/verify_update.py", "--target", target,
                   "--release", found[target], "--manager", os.path.abspath(args.manager),
                   *(["--cache-root", full] if target == "evo" else [])]
        return [one(f"{target}-update", command,
                    dict(os.environ, NBT_SIM_SAVE_SHOTS=os.path.join(out, f"{target}-update")))]

    def check_guard(target: str) -> list[tuple[str, bool, float, str]]:
        """iDrive crashing at its start, on a unit of its own."""
        if target != "evo":
            return []
        env = dict(os.environ, NBT_SIM_EVO_RELEASE=found[target], NBT_SIM_CACHE=full,
                   NBT_SIM_SAVE_SHOTS=os.path.join(out, "evo-guard"))
        return [one("evo-guard", [py, "tests/verify_start_guard.py"], env)]

    with ThreadPoolExecutor(4 * len(targets)) as pool:
        parts = [pool.submit(part, target) for target in targets
                 for part in (check_unit, check_apps, check_update, check_guard)]
        results = [row for part in parts for row in part.result()]

    keep(out, args, found, sources, results, checker)
    lines = ["# Release check", ""]
    for target in targets:
        fields = release_info(found[target])[1]
        lines.append(f"- {NAMES[target]}: NBT Manager {fields.get('version', '?')} "
                     f"(`{found[target]}`)")
    if checker[0]:
        lines.append(f"- Simulator: {checker[0]}, known problems {checker[1]}")
    lines += first_failures(out, results)
    lines += ["", "| Step | Result | Minutes | Summary |", "| --- | --- | --- | --- |"]
    for name, passed, minutes, log in results:
        summary = summary_of(log)
        if "-again" in os.path.basename(log):
            summary = f"failed at first ({name}.log), then done again several times: {summary}"
        missing = "" if passed else left_out(log)
        if missing:
            summary = f"left something out: {missing.replace('|', '/')}; {summary}"
        lines.append(f"| {name} | {'pass' if passed else '**FAIL**'} | {minutes:.1f} | {summary} |")
    ok = all(passed for _, passed, _, _ in results)
    lines += ["", "PASSED" if ok else "FAILED", ""]
    text = "\n".join(lines)
    with open(os.path.join(out, "report.md"), "w", encoding="utf-8") as fh:
        fh.write(text)
    print("\n" + text + f"\nrelease-check: {out}", flush=True)
    if ok and args.record:
        tool = os.path.join(os.path.abspath(args.manager), "tools", "simulator_check.py")
        return subprocess.run([sys.executable, tool, "record", os.path.join(out, "report.md"), sources]).returncode
    return 0 if ok else 1


def add_parser(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("release-check", help="Every gate before an NBT Manager release, on every unit",
                       description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--manager", default=os.path.join(os.path.dirname(ROOT), "manager"),
                   help="the manager checkout to build (default ../manager; needs QNX_ENV, QNX_SCREEN_LIBDIR, "
                        "RHMI_LIBDIR, and _X86 ones for NBT; NBT_TOOLCHAIN for EntryNav2)")
    p.add_argument("--version", help="a published release instead (X.Y.Z)")
    p.add_argument("--evo-release", help="NBT EVO's release file instead")
    p.add_argument("--nbt-release", help="NBT's release file (-x86) instead")
    p.add_argument("--entrynav2-release", help="EntryNav2's release file instead")
    p.add_argument("--record", action="store_true",
                   help="write the pass into the manager checkout: its release needs it")
    p.add_argument("--again", metavar="OUT", help="go on with the failed check in this folder: only what did not pass, several times")
    p.add_argument("--targets", default="evo,nbt,entrynav2", help="which of evo,nbt,entrynav2 (default all)")
    p.add_argument("--no-apps", action="store_true", help="the gates and the self test only")
    p.add_argument("--only", default="", help="catalog application ids for the sweep, comma-separated")
    p.add_argument("--seconds", type=float, default=15.0, help="how long each application runs")
    p.add_argument("--evo-cache", default=paths.FULL_CACHE_ROOT, help=f"NBT EVO's full image (default {paths.FULL_CACHE_ROOT})")
    p.add_argument("--out", help="report folder (default ~/.cache/nbt-sim/release-check/<time>)")
    p.set_defaults(func=run)
