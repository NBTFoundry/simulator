# SPDX-License-Identifier: MPL-2.0
"""The commands that drive a running unit, one started with `up` or `app`, in a window or not:
for scripts and agents. Each ends when it is done, with 0 when it worked."""
from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import os
import re
import signal
import subprocess
import sys
import time
from typing import Optional

from . import catalog, drive
from .gpu import gpu_rpc
from .manager import installed_version, release_info, ssh_rc
from .phone import SimPhone, install_package, touches, wait_for
from .qemu import SimSupervisor
from .qmp import QmpClient
from .targets import TARGETS, get_target

CTL = """What the driver does with the iDrive controller, one after the other:

  turn N              N steps, right or (negative) left
  push                press the knob
  tilt up|down|left|right
  tap X Y             a finger on the touch screen (NBT EVO), in its pixels (1440 x 540)
  swipe X Y X Y       the finger goes from the first place to the second
  back, menu, option  press the key
  hold KEY SECONDS    hold it (BACK for 2 s leaves an application); KEY: also push
  wait SECONDS

What the car does:

  reverse on|off      reverse gear, and iDrive's parking screen
  call ring [NAME]    a telephone call; also: call accept, call end
  guidance on|off     a spoken prompt over the music (NBT EVO)
  rpm N               the engine's speed

  nbt-sim ctl menu wait 2 push turn 2 push
  nbt-sim ctl hold back 2
  nbt-sim ctl reverse on wait 5 reverse off

Anything else is one command for the simulated car (docs/how-it-works.md): nbt-sim ctl conn list"""
STEPS = ("turn", "push", "tilt", "tap", "swipe", "back", "menu", "option", "hold", "wait", "reverse", "call", "guidance", "rpm")


def turns(steps: int) -> list[int]:
    """A turn as the knob reports it, a few steps at a time: NBT Manager does not take one report of many."""
    way = 1 if steps > 0 else -1
    return [way * min(6, abs(steps) - done) for done in range(0, abs(steps), 6)]


class NotRunning(SystemExit):
    pass


def running_units(cache_roots: list[str]) -> list[str]:
    """`--target T --profile P` of each unit that runs."""
    found = []
    for root in dict.fromkeys(cache_roots):
        for target in TARGETS.values():
            runs = os.path.join(root, target.id, "runs")
            for profile in sorted(os.listdir(runs)) if os.path.isdir(runs) else []:
                if load_state(target.id, profile, root):
                    found.append(f"--target {target.id} --profile {profile}")
    return found


def load_state(target: str, profile: str, cache_root: Optional[str]) -> Optional[dict]:
    """state.json of a unit that runs; None when it does not."""
    sup = SimSupervisor(get_target(target), profile=profile, cache_root=cache_root)
    path = os.path.join(sup.run_dir, "state.json")
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
        os.kill(int(state["pid"]), 0)
    except (OSError, ValueError, KeyError):
        return None
    return state


def state_of(args: argparse.Namespace) -> dict:
    state = load_state(args.target, args.profile, args.cache_root)
    if state:
        return state
    from . import paths
    others = running_units([args.cache_root, paths.CACHE_ROOT, paths.FULL_CACHE_ROOT])
    start = f"nbt-sim up --target {args.target}" + (f" --profile {args.profile}" if args.profile != "stock" else "")
    raise NotRunning(f"nbt-sim: {args.target} (profile {args.profile}) is not running. Start it: {start}"
                     + (f". Running: {'; '.join(others)}" if others else ""))


def attach(args: argparse.Namespace) -> SimSupervisor:
    return SimSupervisor.attached(get_target(args.target), args.profile, args.cache_root, state_of(args))


def phone_of(sup: SimSupervisor) -> SimPhone:
    """The phone this unit knows; the manager answers it while it is open."""
    phone = SimPhone(sup, key=os.path.join(sup.run_dir, "phone.pem"))
    phone.trust()
    return phone


def need_manager(sup: SimSupervisor) -> None:
    if not drive.has_manager(sup):
        raise RuntimeError("no NBT Manager on this unit: nbt-sim install nbt-manager-X.Y.Z.nbtr")


def cmd_ctl(args: argparse.Namespace) -> int:
    sup, words = attach(args), list(args.words)
    controller = f"{sup.target.controller} ctl"
    steps: list[str] = []  # for the unit's shell, or "sleep N" here
    try:
        while words:
            word = words.pop(0)
            if word == "turn":
                steps += [f"{controller} turn {part}" for part in turns(int(words.pop(0)))]
            elif word == "push":
                steps.append(f"{controller} push")
            elif word == "tilt" and words[0] in ("up", "down", "left", "right"):
                steps.append(f"{controller} tilt {words.pop(0)}")
            elif word in ("tap", "swipe"):
                if sup.target.id != "evo":
                    raise RuntimeError(f"{sup.target.display_name} has no touch screen here")
                steps += [f"{controller} {step}" for step in touches([int(words.pop(0)) for _ in range(2 if word == "tap" else 4)])]
            elif word in ("back", "menu", "option"):
                steps.append(f"{controller} key {word}")
            elif word == "hold" and words[0] in ("push", "back", "menu", "option"):
                key, seconds = words.pop(0), float(words.pop(0))
                key = key if key == "push" else f"key {key}"
                steps += [f"{controller} {key} down", f"sleep {seconds}", f"{controller} {key} up"]
            elif word in ("reverse", "guidance") and words[0] in ("on", "off"):
                steps.append(f"{controller} {word} {words.pop(0)}")
            elif word == "rpm":
                steps.append(f"{controller} rpm {int(words.pop(0))}")
            elif word == "call" and words[0] in ("ring", "accept", "end"):
                name = [words.pop(1)] if words[0] == "ring" and len(words) > 1 and words[1] not in STEPS else []
                steps.append(f"{controller} call {' '.join([words.pop(0), *name])}")
            elif word == "wait":
                steps.append(f"sleep {float(words.pop(0))}")
            elif not steps:
                steps.append(f"{controller} {' '.join([word, *words])}")
                words = []
            else:
                raise ValueError(word)
    except (ValueError, IndexError):
        raise RuntimeError(f"not a step for the controller: {' '.join(args.words)}\n\n{CTL}") from None
    for waits, group in itertools.groupby(steps, lambda step: step.startswith("sleep ")):
        if waits:
            time.sleep(sum(float(step[6:]) for step in group))
            continue
        rc, out, err = ssh_rc(sup, " && ".join(group), timeout=120.0)
        if set(out.split()) != {"ok"}:
            print(out, end="")
        if rc:
            raise RuntimeError(err.strip() or f"the controller answers {rc}")
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    sup = attach(args)
    need_manager(sup)
    with drive.saying_when_idrive_died(sup):
        if args.app:
            drive.open_app(sup, args.app)
        else:
            drive.open_manager(sup)
    print(f"{args.app} runs" if args.app else "NBT Manager is open")
    return 0


def cmd_leave(args: argparse.Namespace) -> int:
    sup = attach(args)
    apps = [app for app in drive.installed(sup) if drive.running(sup, app)]
    if not apps:
        print("no application runs")
        return 0
    held = drive.leave_app(sup, lambda: not any(drive.running(sup, app) for app in apps))
    if not wait_for(lambda: not any(drive.running(sup, app) for app in apps), 15.0):
        raise RuntimeError(f"{' '.join(apps)}: still there after BACK was held {held:.0f} s")
    print(f"{' '.join(apps)}: left, BACK held {held:.1f} s")
    return 0


def cmd_install(args: argparse.Namespace) -> int:
    sup = attach(args)
    files = []
    for path in args.files:  # all of them, before the first is installed
        if not os.path.exists(path) and re.fullmatch(r"[a-z0-9-]+", path):
            listed = catalog.packages(args.target, [path])
            if not listed:
                raise RuntimeError(f"{path}: neither a file nor an application of the catalog for this unit")
            path = listed[0]
        files.append(path)
        if not os.path.isfile(path):
            raise RuntimeError(f"no such file: {path}")
        if not path.endswith((".nbt", ".nbtr")):
            raise RuntimeError(f"{os.path.basename(path)}: neither an application (.nbt) nor a manager release (.nbtr)")
    for path in files:
        name = os.path.basename(path)
        if path.endswith(".nbtr"):
            old = release_info(path)[1].get("version", "?")
            print(f"{name}: installing, then the screen starts again", flush=True)
            with drive.saying_when_idrive_died(sup):
                drive.install_release(sup, path)
            print(f"NBT Manager {old}: installed")
        else:
            need_manager(sup)
            with drive.saying_when_idrive_died(sup):
                drive.open_manager(sup)
            drive.back_to_apps(sup)
            phone = phone_of(sup)
            try:
                before = phone.apps()
                result = install_package(phone, path, timeout=600.0, log=lambda text: None,
                                         shown=lambda: drive.shown_screen(sup) == "review")
                if result[1:2] != ["installed"]:
                    raise RuntimeError(f"{name}: not installed: {' '.join(result[1:] or result) or 'no answer'}")
                time.sleep(1.5)
                drive.ctl(sup, "push")  # OK, on the result
                wait_for(lambda: drive.shown_screen(sup) != "result", 10.0)  # else the next one's way to the list is a BACK too many
                now = phone.apps()
                new = [f"{app} {now[app][0]}" for app in now if now.get(app) != before.get(app)]
                print(f"{' '.join(new) or name}: installed")
            finally:
                phone.close()
    return 0


def cmd_apps(args: argparse.Namespace) -> int:
    sup = attach(args)
    for app in drive.installed(sup):
        print(f"{app}\t{'running' if drive.running(sup, app) else 'stopped'}")
    return 0


def cmd_log(args: argparse.Namespace) -> int:
    sup = attach(args)
    if args.app == "manager":
        files = f"{drive.DEBUG_LOG}.1 {drive.DEBUG_LOG}"
    elif args.app == "idrive":
        files = "/tmp/hmi-trace.log"
        if sup.target.os == "linux":  # its log service gives each line once: they are kept beside it
            files = "/tmp/nbt-sim-idrive.log"
            ssh_rc(sup, f"dlt-receive -a localhost >> {files} 2>/dev/null & sleep 2; kill $!; echo >> {files}", timeout=60.0)
    elif args.app == "cluster":  # what the driver would read there (NBT EVO, EntryNav2)
        files = "/tmp/sim-kombi.log"
    elif args.app == "system":
        rc, out, _ = ssh_rc(sup, "dmesg" if sup.target.os == "linux" else "sloginfo", timeout=120.0)
        print(out, end="")
        return rc
    else:
        folder = f"{drive.ROOT}/state/{args.app}"
        files = f"{folder}/output.log.1 {folder}/output.log"
    out = ssh_rc(sup, f"cat {files} 2>/dev/null", timeout=300.0)[1]
    if not out:
        raise RuntimeError(f"no log of {args.app}")
    lines = out.splitlines()
    print("\n".join(lines[-args.lines:] if args.lines else lines))
    return 0


def cmd_down(args: argparse.Namespace) -> int:
    sup, state = attach(args), state_of(args)
    if state.get("ready"):
        drive.flush(sup)
    try:
        with QmpClient(state["qmp_sock"], timeout=5.0) as qmp:
            qmp.quit()
    except OSError:  # it does not answer: its own process ends it
        os.kill(int(state["supervisor"]), signal.SIGTERM)
    if not wait_for(lambda: not sup.is_running(), 20.0, 0.1):
        raise RuntimeError(f"{args.target}/{args.profile}: its process {state.get('supervisor', '?')} does not end")
    print(f"Stopped {args.target}/{args.profile}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state = state_of(args)
    with QmpClient(state["qmp_sock"], timeout=5.0) as qmp:
        state["qmp_status"] = qmp.query_status()
    if state.get("gpu_sock"):
        state["gpu"] = gpu_rpc(state["gpu_sock"], {"cmd": "status"})
    if state["ready"] and re.fullmatch(r"[0-9.]*", state["manager"]):  # updated or removed since it started
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            state["manager"] = installed_version(attach(args)) or ("" if not drive.has_manager(attach(args)) else state["manager"])
    print(json.dumps(state, indent=2))
    return 0


def add_parsers(sub: argparse._SubParsersAction, common: argparse.ArgumentParser) -> None:
    def command(name: str, text: str, func, **more) -> argparse.ArgumentParser:
        p = sub.add_parser(name, parents=[common], help=text, **more)
        p.add_argument("--profile", default="stock", help="app: the unit of the menu entries")
        p.set_defaults(func=func)
        return p

    command("down", "Stop a running unit", cmd_down)
    command("status", "What runs, and how to reach it (JSON)", cmd_status)
    p = command("ctl", "Use the iDrive controller", cmd_ctl, description=CTL,
                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("words", nargs=argparse.REMAINDER, metavar="STEP")
    p = command("open", "Open NBT Manager from iDrive's menu, or start an installed application", cmd_open)
    p.add_argument("app", nargs="?", help="the application's id")
    command("leave", "Leave the running application: BACK held until it is gone", cmd_leave)
    p = command("install", "Install applications (.nbt, or their names in the catalog: from a phone, confirmed on the screen) "
                "or a manager (.nbtr)",
                cmd_install)
    p.add_argument("files", nargs="+", metavar="FILE|NAME")
    command("apps", "The installed applications", cmd_apps)
    p = command("log", "The log of an application, or of: manager, idrive, system, cluster", cmd_log)
    p.add_argument("app")
    p.add_argument("-n", "--lines", type=int, default=0, help="only the last ones")
