#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The window (`nbt-sim app`) and its fast start, on a display of its own (Xvfb).

    tests/verify_app.py [evo|nbt|entrynav2 ...]      (default: the units set up here)

Per unit: the first start boots and saves; the next one goes on from there, with the same
picture, the PC's time, a clean disk, sound and the controller; one whose saved start is damaged
boots again. Different units may run at the same time, each once."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import tempfile
import time

from simtest import ROOT, changed, check, newest_release, read_bmp, ssh_ok, ssh_rc, wait_until

sys.path.insert(0, os.path.join(ROOT, "tools"))
from app_sweep import show_manager  # noqa: E402
from verify_nbt import wav_tone  # noqa: E402

from nbtsim import paths  # noqa: E402
from nbtsim.gpu import gpu_rpc  # noqa: E402
from nbtsim.phone import SimPhone  # noqa: E402
from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402

PROFILE = "verify-app"
START = f"import sys; from nbtsim import app, cli; app.PROFILE = {PROFILE!r}; sys.exit(cli.main(sys.argv[1:]))"


SMOKE = {
    "evo": "/opt/mm/bin/audioconn -b 0xb8; LD_LIBRARY_PATH=/opt/mm/lib:$LD_LIBRARY_PATH audio-smoke 1 1000; "
           "/opt/mm/bin/audioconn -r 0xb8",
    "nbt": "audio-smoke 1 1000",
    "entrynav2": "/nbt-sim/bin/audio-smoke entertainment 1000",
}


class Window:
    """One `nbt-sim app`, from its start until its window is closed."""

    def __init__(self, unit: str, display: str, folder: str) -> None:
        target = get_target(unit)
        # Only its paths and ports: the unit itself is the application's.
        self.sup = SimSupervisor(target=target, profile=PROFILE, ssh_port=target.default_ssh_port + 20)
        self.log = tempfile.mkstemp(suffix=".log", dir=folder)[1]
        self.shot = os.path.join(folder, "screen.bmp")
        self.begun = time.monotonic()
        env = dict(os.environ, DISPLAY=display, PYTHONPATH=os.path.join(ROOT, "host"), SDL_VIDEODRIVER="x11")
        env.pop("WAYLAND_DISPLAY", None)
        # Sound that plays for the tests alone.
        self.wav = os.path.join(folder, "sound.wav")
        env.update(SDL_AUDIODRIVER="dummy", NBT_SIM_AUDIODEV=f"wav,path={self.wav}")
        self.proc = subprocess.Popen([sys.executable, "-c", START, "app", "--target", unit, "--log", self.log], env=env)

    def said(self) -> str:
        if not os.path.exists(self.log):
            return ""
        with open(self.log, encoding="utf-8", errors="replace") as fh:
            return fh.read()

    def up(self, timeout: float) -> float:
        """Seconds until it takes keys."""
        wait_until(lambda: "\nSSH: " in self.said() or self.proc.poll() is not None, timeout, 0.1)
        if "\nSSH: " not in self.said():
            raise AssertionError(f"FAIL: the window is not ready in {timeout:.0f} s:\n{self.said()}")
        return time.monotonic() - self.begun

    def rpc(self, **command: str) -> None:
        gpu_rpc(self.sup.gpu_sock, dict(command))

    def picture(self) -> list[bytes]:
        self.rpc(cmd="screenshot", path=self.shot)
        return read_bmp(self.shot)[2]

    def loud(self) -> int:
        """Frames of sound heard so far."""
        if self.sup.target.qemu_sound:
            return wav_tone(self.wav)[1]
        return int(gpu_rpc(self.sup.gpu_sock, {"cmd": "audio"}).get("loud_frames", 0))

    def close(self) -> int:
        self.rpc(cmd="quit")
        return self.proc.wait(30)

    def end(self) -> None:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            self.proc.wait(30)


def verify(unit: str, display: str, folder: str) -> None:
    print(f"\n=== {unit} ===", flush=True)
    windows: list[Window] = []

    def window() -> Window:
        windows.append(Window(unit, display, folder))
        return windows[-1]

    linux = get_target(unit).os == "linux"
    marker = "/var/local/verify-app" if linux else "/var/opt/verify-app"
    note = os.path.join(SimSupervisor(target=get_target(unit), profile=PROFILE).run_dir, "ready.json")
    if os.path.exists(note):
        os.unlink(note)
    try:
        first = window()
        booted = first.up(240.0)
        check("saved for the next start" in first.said(), f"the first start boots the unit and saves it ({booted:.0f} s)")
        saved_at = time.time() // 60
        before = first.picture()
        ssh_ok(first.sup, f"echo x > {marker}")
        check(first.close() == 0, "closing the window ends it")

        while time.time() // 60 == saved_at:  # so that the clock shows whether it was set
            time.sleep(0.5)
        second = window()
        took = second.up(60.0)
        said = second.said()
        check("booting" not in said and "no fast start" not in said and took < 10.0, f"the next one is there in {took:.1f} s")
        time.sleep(1.5)
        points = changed(before, second.picture())
        # NBT Manager's own screen has a moving part.
        check(points < (6000 if unit == "nbt" else 200), f"with the same picture ({points} points differ)")
        check(ssh_rc(second.sup, f"test -e {marker}")[0] != 0, "a clean unit: nothing of the session before")

        def time_shown() -> bool:
            now = time.localtime()
            values = ssh_ok(second.sup, f"{second.sup.target.controller} ctl status").upper()
            return any(" 515:" in line.replace("E0.00", "") and f"{now.tm_hour:02X} {now.tm_min:02X}" in line
                       for line in values.splitlines())

        check(wait_until(time_shown, 5.0), "the car's clock has the PC's time")
        silence = second.loud()
        ssh_ok(second.sup, SMOKE[unit])
        check(wait_until(lambda: second.loud() - silence > 40000, 5.0), "a second of sound is heard")
        if unit == "nbt":  # the manager is open
            phone = SimPhone(second.sup)
            phone.trust()
            check(phone.apps() == {}, "a phone reaches the manager")
            phone.close()
        for event in ("push",) if unit == "nbt" else ("turn 1", "push"):  # there: Settings, elsewhere a menu
            second.rpc(cmd="input", event=event)
            time.sleep(1.0)
        check(wait_until(lambda: changed(before, second.picture()) > 8000, 10.0), "the controller works")
        if unit == "evo" and second.sup.target.capture_shim and "NBT Manager" in said:
            for command, pause in (("key menu", 4.0), ("turn -1", 2.0)):  # back to the first tile
                ssh_ok(second.sup, f"sim-most ctl {command}")
                time.sleep(pause)
            trace = ssh_ok(second.sup, "cat /tmp/hmi-trace.log", timeout=60.0)
            entry = re.search(r"Assigned new FID (\d+) for <app 'NbtManager', RemoteId: 1>", trace)
            check(entry is not None, "iDrive has the manager's entry")
            show_manager(second.sup, int(entry.group(1)))  # type: ignore[union-attr]
            check(True, "the manager opens from it with the controller")
        if unit == "nbt":
            titles = second.said().count("\nstarting NBT Manager")
            second.rpc(cmd="input", event=f"drop {newest_release(unit)}")
            check(wait_until(lambda: second.said().count("\nstarting NBT Manager") > titles, 30.0),
                  "a release dropped on the window is installed")
            time.sleep(5.0)
        check(second.close() == 0, "closed")

        with open(os.path.join(second.sup.run_dir, "snapshot-ready.gl"), "r+b") as fh:
            fh.truncate(10)
        third = window()
        again = third.up(240.0)
        check("no fast start" in third.said() and "saved for the next start" in third.said(),
              f"a damaged one is left and the unit booted ({again:.0f} s)")
    except Exception:
        if windows:
            print(windows[-1].said(), flush=True)
        raise
    finally:
        for one in windows:
            one.end()


def main() -> int:
    units = sys.argv[1:] or [unit for unit in ("evo", "nbt", "entrynav2") if paths.has_image(unit)]
    signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(143))  # with what it started
    read_end, write_end = os.pipe()
    server = subprocess.Popen(["Xvfb", "-displayfd", str(write_end), "-screen", "0", "1600x700x24", "-nolisten", "tcp"],
                              pass_fds=[write_end], stderr=subprocess.DEVNULL)
    os.close(write_end)
    try:
        display = ":" + os.read(read_end, 16).decode().strip()
        for unit in units:
            with tempfile.TemporaryDirectory(prefix="nbt-sim-verify-app-") as folder:
                verify(unit, display, folder)
    finally:
        server.terminate()
        server.wait()
    print("\nALL PASSED", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
