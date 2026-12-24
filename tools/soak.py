#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""NBT Manager opened, used and closed for hours on a clean unit: what goes wrong once in a
hundred times. Each round does one thing at random as a driver would (open and close, close at
once, turn through the applications, move one, start an application and leave it or go to iDrive
and come back), now and then with a slow disk or a busy unit. After each round it looks for crash
reports, a lost heartbeat, an iDrive that is gone.

  tools/soak.py [--target nbt] [--hours 4] [--release FILE] [--apps snes9x,gauges] [--seed N] [--out DIR]

In DIR: rounds.log (what was done, and how long it took), debug.log (the manager's), and for each
problem a folder problem-N (the last rounds, the crash reports, the manager's log, the picture).
The slow disk is QEMU's limit on writes (--slow-writes a second): the car's flash while it is
busy. The same --seed does the same rounds. Exit status 0: no problem."""
from __future__ import annotations

import argparse
import collections
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))

from nbtsim import aside, catalog, drive, paths  # noqa: E402
from nbtsim.drive import DEBUG_LOG  # noqa: E402
from nbtsim.manager import ssh_rc  # noqa: E402
from nbtsim.phone import ctl, wait_for  # noqa: E402
from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402
from nbtsim.use import load_state  # noqa: E402

PROFILE, PORT = "soak", 135
WRONG = re.compile(r"heartbeat or lease lost|heartbeat not written|not ready within|GUI loop: .*(?:errno|failed)|crash report .*(?:failed|not)")
SLOWEST = re.compile(r"slowest (\d+) ms")
BUSY = {"evo": 40000, "nbt": 300000, "entrynav2": 300000}  # steps of a shell's loop: some seconds of a processor
NBT_ROUNDS = 400  # NBT's iDrive answers 1000 focus events, then none until it starts again (NBT Manager up to 0.54.2: 200)
WEIGHTS = {"open": 5, "at once": 3, "again": 3, "browse": 4, "move": 2, "application": 4, "come back": 2, "menu at once": 1}


class Problem(Exception):
    pass


class Soak:
    def __init__(self, args: argparse.Namespace) -> None:
        self.unit, self.args, self.out = args.target, args, args.out
        self.random = random.Random(args.seed)
        self.port = get_target(self.unit).default_ssh_port + PORT
        self.rounds: collections.deque[str] = collections.deque(maxlen=30)
        self.problems, self.stuck, self.slowest, self.reports = 0, 0, 0, set()
        self.counts: collections.Counter[str] = collections.Counter()
        self.mode = ""

    # --- the unit ---

    def cli(self, *words: str, timeout: float = 600.0) -> str:
        cache = ["--cache-root", os.environ["NBT_SIM_CACHE"]] if os.environ.get("NBT_SIM_CACHE") else []
        done = subprocess.run([os.path.join(ROOT, "bin", "nbt-sim"), words[0], "--target", self.unit, *cache, "--profile", PROFILE,
                               *words[1:]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        said = done.stdout.decode(errors="replace").strip()
        if done.returncode:
            raise RuntimeError(f"nbt-sim {' '.join(words)}: {said}")
        return said

    def start(self) -> None:
        release = ["--release", self.args.release] if self.args.release else []
        print(self.cli("up", "--boot", "--headless", "-d", "--ssh-port", str(self.port), *release), flush=True)
        root = paths.image_root(self.unit)
        state = load_state(self.unit, PROFILE, root)
        assert state
        self.sup = SimSupervisor.attached(get_target(self.unit), PROFILE, root, state)
        for name in self.args.apps.split(","):
            files = catalog.packages(self.unit, [name])
            if files:
                print(self.cli("install", files[0]), flush=True)
        self.apps = drive.installed(self.sup)

    def disk(self, writes: int) -> None:
        """The writes a second its disks take; 0: as many as there are."""
        with self.sup.qmp() as qmp:
            for disk in qmp.execute("query-block"):
                inserted = disk.get("inserted") or {}
                if disk.get("device") and inserted and not inserted.get("ro"):
                    qmp.execute("block_set_io_throttle", {"device": disk["device"], "bps": 0, "bps_rd": 0, "bps_wr": 0, "iops": 0,
                                                          "iops_rd": 0, "iops_wr": writes})

    def load(self) -> None:
        try:
            ssh_rc(self.sup, f"i=0; while test $i -lt {BUSY[self.unit]}; do i=$((i+1)); done", timeout=120.0)
        except (OSError, subprocess.TimeoutExpired):
            pass

    # --- a round ---

    def close(self) -> None:
        ctl(self.sup, "key menu")
        if not wait_for(lambda: not drive.gui_live(self.sup), 20.0, 0.2):
            raise Problem("MENU did not close the manager in 20 s")

    def pause(self, least: float, most: float) -> None:
        time.sleep(self.random.uniform(least, most))

    def act(self, what: str) -> None:
        sup, dice = self.sup, self.random
        if what in ("application", "come back", "menu at once") and self.apps:
            app = dice.choice(self.apps)
            # One aside (it left the screen for iDrive) keeps the next from starting: the manager
            # ends it after two minutes.
            for other in self.apps:
                if other != app and not wait_for(lambda: not drive.running(sup, other), 140.0, step=3.0):
                    raise Problem(f"{other} is still there, two minutes after it left the screen")
            if what == "menu at once" and self.unit != "evo":
                aside.menu_as_it_starts(sup, app, dice.uniform(0.0, 1.2))
                if drive.gui_live(sup):
                    self.close()
                return
            drive.open_app(sup, app)
            self.pause(1.0, 8.0)
            if what == "come back" and self.unit != "evo":  # there MENU is the application's
                try:
                    for remark in aside.leave_and_return(sup, app, dice.uniform(0.5, 25.0), dice):
                        self.note(f"  {remark}")
                    if drive.gui_live(sup):
                        self.close()
                    return
                except drive.Behind:  # NBT Manager up to 0.54.2: BACK ends it all the same, but it comes up once more
                    self.note(f"  {app}'s App shortcut resumed it behind iDrive")
                    drive.leave_app(sup, lambda: not drive.running(sup, app))
                    if not wait_for(lambda: drive.gui_live(sup), 15.0):
                        return
                    wait_for(lambda: drive.running(sup, app), 15.0)
                    time.sleep(2.0)
            drive.leave_app(sup, lambda: not drive.running(sup, app))
            if not wait_for(lambda: not drive.running(sup, app), 15.0):
                raise Problem(f"{app} is still there after BACK was held")
            self.pause(0.0, 2.0)
            if drive.gui_live(sup):
                self.close()
            return
        drive.open_manager(sup)
        if what == "open":
            self.pause(0.0, 12.0)
        elif what == "again":
            for _ in range(dice.randint(1, 3)):
                self.close()
                self.pause(0.0, 0.5)
                drive.open_manager(sup)
        elif what == "browse":
            for _ in range(dice.randint(4, 15)):
                ctl(sup, dice.choice(["turn 1", "turn -1", "turn 3", "turn -3", "tilt left", "tilt right", "tilt up", "tilt down"]))
                self.pause(0.0, 0.6)
        elif what == "move" and self.apps:
            ctl(sup, "push down")
            time.sleep(1.5)
            ctl(sup, "push up")
            ctl(sup, dice.choice(["turn 1", "turn -1", "turn 2"]))
            self.pause(0.1, 0.6)
            ctl(sup, "push")
            self.pause(0.0, 0.5)
        self.close()

    def look(self) -> None:
        """What the round left behind."""
        log = ssh_rc(self.sup, f"cat {DEBUG_LOG} 2>/dev/null", timeout=60.0)[1]
        fresh = log[self.seen:] if len(log) >= self.seen else log
        self.seen = len(log)
        with open(os.path.join(self.out, "debug.log"), "a", encoding="utf-8") as fh:
            fh.write(fresh)
        self.slowest = max([self.slowest, *map(int, SLOWEST.findall(fresh))])
        there = set(ssh_rc(self.sup, f"ls -d {drive.ROOT}/state/*/crash.* 2>/dev/null")[1].split())
        new, self.reports = sorted(there - self.reports), there
        if new:
            raise Problem("crash report: " + " ".join(new))
        wrong = WRONG.search(fresh)
        if wrong:
            raise Problem(f"the manager's log: {wrong[0]}")
        if drive.idrive_died(self.sup):
            raise Problem("iDrive is gone")

    def keep(self, what: str) -> None:
        """What a problem leaves to read."""
        self.problems += 1
        folder = os.path.join(self.out, f"problem-{self.problems}")
        os.makedirs(folder)
        with open(os.path.join(folder, "rounds.txt"), "w", encoding="utf-8") as fh:
            fh.write(f"{what}\n\n" + "\n".join(self.rounds) + "\n")
        for name, command in {
            "debug.log": f"cat {DEBUG_LOG}", "reports.txt": f"for f in {drive.ROOT}/state/*/crash.*; do echo \"== $f\"; cat $f; done",
            "processes.txt": "ps -ef" if self.sup.target.os == "linux" else "pidin ar; pidin", "system.log": "dmesg" if
            self.sup.target.os == "linux" else "sloginfo",
        }.items() if self.answers() else ():
            try:
                said = ssh_rc(self.sup, command, timeout=60.0)[1]
            except (OSError, subprocess.TimeoutExpired) as exc:
                said = f"not read: {exc}"
            with open(os.path.join(folder, name), "w", encoding="utf-8") as fh:
                fh.write(said)
        try:
            self.cli("screenshot", os.path.join(folder, "screen.png"), timeout=30.0)
        except (RuntimeError, subprocess.TimeoutExpired):
            pass

    def answers(self) -> bool:
        try:
            return "yes" in ssh_rc(self.sup, "echo yes", timeout=15.0)[1]
        except (OSError, subprocess.TimeoutExpired):
            return False

    def freeze(self) -> None:
        """A unit that answers nothing any more, as it stands: a snapshot in a copy of its disk (the
        first three), to load again with `-loadvm stuck`."""
        folder = os.path.join(self.out, f"problem-{self.problems}")
        with self.sup.qmp(timeout=120.0) as qmp:
            if self.stuck < 3:
                qmp.execute("stop")
                qmp.execute("human-monitor-command", {"command-line": "savevm stuck"})
                for name in os.listdir(self.sup.run_dir):
                    if name.endswith((".qcow2", ".log", ".bin")):
                        shutil.copy2(os.path.join(self.sup.run_dir, name), folder)
                qmp.execute("cont")
            self.stuck += 1
            qmp.system_reset()

    def recover(self) -> None:
        """The next round starts from iDrive's menu; the unit restarted when it does not."""
        stuck = not self.answers()
        try:
            if stuck:
                self.note(f"  the unit answers nothing any more: problem-{self.problems} has it")
            elif drive.gui_live(self.sup):
                self.close()
            if not stuck and not drive.idrive_died(self.sup):
                return
        except (Problem, RuntimeError, OSError, subprocess.TimeoutExpired):
            pass
        self.restart(stuck)

    def ask_restart(self) -> None:
        """Returns only once the unit is back: the restart takes the connection with it."""
        try:
            ssh_rc(self.sup, "systemctl reboot" if self.sup.target.os == "linux" else "OnOffDSICommander appreset")
        except (OSError, subprocess.TimeoutExpired):
            pass

    def restart(self, stuck: bool = False) -> None:
        state = os.path.join(self.sup.run_dir, "state.json")

        def ready() -> bool:
            with open(state, encoding="utf-8") as fh:
                return bool(json.load(fh)["ready"])

        if stuck:
            self.freeze()
        else:
            threading.Thread(target=self.ask_restart, daemon=True).start()
        if not wait_for(lambda: not ready(), 60.0) or not wait_for(ready, 240.0):
            raise SystemExit("soak: the unit does not come back")

    def note(self, line: str) -> None:
        self.rounds.append(line)
        with open(os.path.join(self.out, "rounds.log"), "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def run(self) -> int:
        self.seen, end = 0, time.monotonic() + self.args.hours * 3600
        number, in_a_row = 0, 0
        names, weights = list(WEIGHTS), list(WEIGHTS.values())
        while time.monotonic() < end and in_a_row < 8:
            number += 1
            if self.unit == "nbt" and number % NBT_ROUNDS == 0:
                self.note("  the unit restarted, as a car's does between drives")
                self.disk(0)
                self.mode = ""
                self.restart()
            what = self.random.choices(names, weights)[0]
            mode = self.random.choices(["", "slow disk", "busy"], [6, 2, 2])[0]
            if (mode == "slow disk") != (self.mode == "slow disk"):
                self.disk(self.args.slow_writes if mode == "slow disk" else 0)
            self.mode = mode
            if mode == "busy":
                for _ in range(2):
                    threading.Thread(target=self.load, daemon=True).start()
            begun, said = time.monotonic(), "ok"
            try:
                self.act(what)
                self.look()
                in_a_row = 0
            except (Problem, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                said, in_a_row = f"PROBLEM {self.problems + 1}: {exc}", in_a_row + 1
            self.counts[what] += 1
            self.note(f"{number} {time.strftime('%H:%M:%S')} {what}{f' ({mode})' if mode else ''} {time.monotonic() - begun:.1f} s {said}")
            if said != "ok":
                print(f"{self.unit}: {self.rounds[-1]}", flush=True)
                self.disk(0)
                self.mode = ""
                self.keep(said)
                self.recover()
        self.disk(0)
        done = ", ".join(f"{name} {count}" for name, count in self.counts.items())
        print(f"{self.unit}: {number} rounds ({done}); slowest frame {self.slowest} ms; problems: {self.problems or 'none'}"
              + ("; given up after 8 in a row" if in_a_row >= 8 else ""), flush=True)
        return 1 if self.problems else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", choices=["evo", "nbt", "entrynav2"], default=paths.default_unit())
    parser.add_argument("--hours", type=float, default=4.0)
    parser.add_argument("--release", help="the manager (default: the newest downloaded)")
    parser.add_argument("--apps", default="snes9x,gauges,diagnostics", help="applications of the catalog")
    parser.add_argument("--seed", type=int, default=int(time.time()))
    parser.add_argument("--slow-writes", type=int, default=40)
    parser.add_argument("--out")
    args = parser.parse_args()
    args.out = os.path.abspath(args.out or os.path.join(paths.CACHE_ROOT, "soak", f"{args.target}-{time.strftime('%Y%m%d-%H%M%S')}"))
    os.makedirs(args.out)
    print(f"{args.target}: seed {args.seed}, {args.out}", flush=True)
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(143))  # with the unit
    soak = Soak(args)
    try:
        soak.start()
        return soak.run()
    finally:
        try:
            soak.cli("down")
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            print(exc, file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
