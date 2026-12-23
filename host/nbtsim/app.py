# SPDX-License-Identifier: MPL-2.0
"""`nbt-sim app`: the simulator as a desktop application.

One window shows the unit's screen. The Evo target with the unit's iDrive (the full
image) starts iDrive with NBT Manager installed in it; without iDrive (the minimal
image, NBT) the manager is shown on its own; the EntryNav2 shows its iDrive, with NBT
Manager when a release for it is given (--release). The
keyboard and the mouse are the iDrive controller:

  Up / Down, mouse wheel      turn the knob
  Enter, Space, left click    press it
  Left / Right                tilt left / right (Shift+Up / Shift+Down: up / down)
  Backspace, Esc, right click BACK
  Home, M                     MENU
  O                           OPTION

A release (.nbtr) dropped on the window is installed and iDrive started again with it.
An application package (.nbt) dropped on the window comes from a phone paired earlier
(the manager on the screen; NBT EVO: opened from iDrive's menu): confirm Install on the
screen (Up, then Enter), as in a car.
Closing the window stops the simulator. Each start is a clean unit (--keep: the
previous run's disk). The first one boots it and saves a snapshot of it with its screen
up; the next ones go on from there, until the release, the image or the simulator is
another one (ready.py). --boot boots it all the same.

The unit's sound plays on the host's default output (NBT EVO with iDrive: sim-ioamp).
The guest keeps the host's clock (no instruction counting, unlike the gates), so sound
plays at its pitch and speed; NBT_SIM_ICOUNT=0 counts instructions as the gates do.
"""
from __future__ import annotations

import argparse
import calendar
import fcntl
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Optional

from . import paths
from .manager import LAUNCHER, install_manager, newest_release, release_info, ssh_rc
from .phone import SimPhone, install_package
from .qemu import SimSupervisor
from .ready import NAME as READY, ReadyStart
from .ssh_util import _make_askpass_env, _ssh_base_args, wait_for_ssh
from .targets import get_target

NAMES = {"evo": "NBT EVO simulator", "nbt": "NBT simulator", "entrynav2": "EntryNav2 simulator"}
PROFILE = "app"


def notify(text: str) -> None:
    """Said in the terminal, and on the desktop for a start from the menu."""
    print(text, flush=True)
    if not sys.stdout.isatty() and shutil.which("notify-send"):
        subprocess.run(["notify-send", "-a", "NBTFoundry simulator", "NBTFoundry simulator", text], check=False)


class GuestShell:
    """One SSH session kept open for the controller: a command per input, no new login each time."""

    def __init__(self, sup: SimSupervisor) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="nbt-sim-app-")
        target = sup.target
        args = _ssh_base_args(target.default_ssh_host, sup.ssh_port, target.default_ssh_user) + ["/bin/sh -l"]
        self.proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=_make_askpass_env(target.default_ssh_password, self._tmp.name), start_new_session=True,
        )

    def run(self, command: str) -> bool:
        if self.proc.poll() is not None or self.proc.stdin is None:
            return False
        try:
            self.proc.stdin.write(f"{command} >/dev/null 2>&1\n".encode())
            self.proc.stdin.flush()
            return True
        except OSError:
            return False

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
        self._tmp.cleanup()


class App:
    def __init__(self, args: argparse.Namespace) -> None:
        self.target = get_target(args.target)
        self.name = NAMES.get(self.target.id, self.target.display_name)
        # Real time for a person: under load a counted clock runs slow, and sound with it.
        os.environ.setdefault("NBT_SIM_ICOUNT", "off")
        self.sup = SimSupervisor(
            target=self.target, profile=PROFILE, cache_root=args.cache_root,
            ssh_port=self.target.default_ssh_port + 20, autostart_ssh=True, fresh_overlay=not args.keep,
            enable_gpu=True, headless_gpu=False, window_title=f"{self.name} - starting",
        )
        self.linux = self.target.os == "linux"  # systemd starts its iDrive
        self.release: Optional[str] = None if args.release == "none" else (
            os.path.abspath(args.release) if args.release else newest_release(self.target.id))
        self.ready = None if args.keep else ReadyStart(self.sup, self.release)
        self.boot = args.boot
        self.pending: list[str] = []  # the window's, for the loop's first turn
        self.idrive = False
        self.phone: Optional[SimPhone] = None
        self.uploading = False
        self.version: Optional[str] = None
        self.shell: Optional[GuestShell] = None

    def title(self, text: str) -> None:
        print(text, flush=True)
        if self.sup.gpu is not None:
            try:
                self.sup.gpu.set_title(f"{self.name} - {text}")
            except Exception:
                pass

    def sh(self, cmd: str, stdin_data: Optional[bytes] = None, timeout: float = 120.0) -> tuple[int, str, str]:
        return ssh_rc(self.sup, cmd, stdin_data=stdin_data, timeout=timeout)

    def install(self, release: str) -> str:
        """The release installed as the installer does; its version."""
        self.title(f"installing NBT Manager {release_info(release)[1].get('version', '?')}")
        return install_manager(self.sup, release)

    @property
    def manager(self) -> str:
        return f"NBT Manager {self.version}" if self.version else "no NBT Manager"

    @property
    def shown(self) -> str:
        """The window's title once the unit is up."""
        if self.linux or self.idrive:
            return f"iDrive, {self.manager}" + (" (MENU > Media/Radio > App Manager)" if self.version else "")
        return self.manager if self.version else "no iDrive in this image and no release: SSH only"

    def start_screen(self) -> None:
        if self.linux:
            self.sh("systemctl start HmiMain3D")
        elif self.idrive:
            self.title(f"starting iDrive ({self.manager})")
            self.sh("rm -f /tmp/hmi.log; ( ( exec </dev/null >/tmp/hmi.log 2>&1; sim-hmi; echo rc=$? ) & ); echo STARTED")
        elif self.version:
            self.title(f"starting {self.manager}")
            self.sh(f"rm -f /dev/shmem/nbt-manager-hmi; ({LAUNCHER} --open >/tmp/mgr.log 2>&1 &); echo STARTED")
            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline and self.sh("test -e /dev/shmem/nbt-manager-gui-live")[0] != 0:
                time.sleep(1.0)
            # What the plugin writes when iDrive opens the manager's entry.
            self.sh("umask 077; cat > /dev/shmem/nbt-manager-hmi && chmod 600 /dev/shmem/nbt-manager-hmi",
                    stdin_data=b"1 show\n")
        self.title(self.shown)

    def stop_screen(self) -> None:
        if self.linux:
            self.sh("systemctl stop HmiMain3D")
            return
        self.sh("slay -s TERM HmiMain3D nbt-manager-launcher nbt-manager-gui 2>/dev/null; "
                "rm -f /dev/shmem/nbt-manager-hmi; true")
        time.sleep(3.0)
        self.sh("slay -s KILL HmiMain3D 2>/dev/null; true")

    def upload(self, path: str) -> None:
        """An application package from the phone, on a thread of its own: the keys go on
        to the guest meanwhile, for Install on the review."""
        name = os.path.basename(path)
        try:
            if self.phone is None:
                self.phone = SimPhone(self.sup)
                self.phone.trust()
            result = install_package(self.phone, path, timeout=600.0,
                                     log=lambda text: self.title(f"{name}: confirm Install on the screen"),
                                     confirm=False)
            state = result[1] if len(result) > 1 else "?"
            self.title(f"{name}: {state}" + (f" ({result[2]})" if len(result) > 2 and state != "installed" else ""))
        except Exception as exc:
            self.title(f"{name}: not installed ({exc})")
        finally:
            self.uploading = False

    def dropped(self, path: str) -> Optional[str]:
        if path.endswith(".nbt") and os.path.isfile(path):
            if not self.target.phone_ip:
                self.title(f"{os.path.basename(path)}: this target has no phone Wi-Fi yet; install apps on NBT")
            elif self.uploading:
                self.title(f"{os.path.basename(path)}: one package at a time")
            else:
                self.uploading = True
                threading.Thread(target=self.upload, args=(path,), daemon=True).start()
            return None
        if not path.endswith(".nbtr") or not os.path.isfile(path):
            self.title(f"not a manager release (.nbtr) or an application (.nbt): {os.path.basename(path)}")
            return None
        self.stop_screen()
        try:
            self.version = self.install(path)
        except RuntimeError as exc:
            self.start_screen()
            self.title(f"{exc} (still {self.version or 'no manager'})")
            return None
        self.start_screen()
        return self.version

    def window_open(self) -> bool:
        gpu = self.sup.gpu
        return gpu is not None and gpu.proc is not None and gpu.proc.poll() is None

    def find_out(self) -> None:
        """What the running unit is: its iDrive, once SSH answers."""
        t = self.target
        if not wait_for_ssh(t.default_ssh_host, self.sup.ssh_port, t.default_ssh_user, t.default_ssh_password,
                            timeout=120.0):
            raise RuntimeError("the guest's SSH did not come up")
        self.idrive = self.sh("test -x /opt/hmi/bin/HmiMain3D && test -f /etc/someip/someip.conf")[0] == 0

    def set_clock(self) -> bool:
        now = calendar.timegm(time.localtime())  # the unit has no time zone: the PC's time of day
        return "ok" in self.sh(f"{self.target.controller} ctl clock {now}", timeout=30.0)[1].split()

    def resume(self) -> bool:
        """The unit as the first start left it; False: there is none such, or it does not load."""
        if self.boot or self.ready is None or not self.ready.there():
            return False
        self.sup.fresh_overlay, self.sup.snapshot = False, READY
        try:
            self.sup.start()
            if not self.set_clock():  # it stands at the snapshot's time
                raise RuntimeError("the unit does not take the time")
            self.find_out()
        except Exception as exc:
            print(f"no fast start: {exc}", flush=True)
            self.sup.stop()
            self.ready.forget()
            self.sup.fresh_overlay, self.sup.snapshot = True, ""
            return False
        self.version = release_info(self.release)[1].get("version") if self.release else None
        self.title(self.shown)
        return True

    def start(self) -> None:
        """The unit booted, the release installed, and all of it kept for the next start."""
        self.sup.start()
        self.title("booting")
        self.sup.wait_for_boot(min_count=1, timeout=180.0)
        if self.ready is not None:
            self.ready.booted()
        self.find_out()
        if self.release and self.linux:
            self.stop_screen()  # it has started with the unit
        self.version = self.install(self.release) if self.release else None
        self.start_screen()
        if self.ready is None or not (self.version or self.idrive or self.linux) or not self.set_clock():
            return
        shown = self.shown
        self.title(f"{self.manager}: getting ready, keys in a moment")
        try:
            if self.ready.wait(90.0, self.window_open):
                self.ready.save()
                print("saved for the next start", flush=True)
        except Exception as exc:  # the next start boots again
            print(f"not saved for the next start: {exc}", flush=True)
        if self.window_open():
            # Keys pressed before iDrive was there are gone; a file dropped is not.
            self.pending = [e for e in self.sup.gpu.events() if e.startswith("drop ")]  # type: ignore[union-attr]
            self.title(shown)

    def run(self) -> int:
        # Stopped from outside (a logout, kill): the emulator stops with it, as on closing.
        signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(143))
        t = self.target
        try:
            if not self.resume():
                self.start()
            controller = self.sh(f"test -x {t.controller}")[0] == 0
            self.shell = GuestShell(self.sup) if controller else None
            if not controller:
                self.title(f"NBT Manager {self.version}: no controller in this image (no keys)"
                           if self.version else "no controller in this image")
            print(f"SSH: {t.default_ssh_host}:{self.sup.ssh_port} ({t.default_ssh_user}); "
                  f"serial log {self.sup.serial_log_path}", flush=True)
            while True:
                gpu = self.sup.gpu
                if gpu is None or not self.window_open():
                    return 0  # the window was closed
                if self.sup.proc is None or self.sup.proc.poll() is not None:
                    notify(f"{self.name}: the emulator stopped (log {self.sup.serial_log_path})")
                    return 1
                try:
                    events = gpu.events()
                except OSError:
                    events = []  # the window is closing: seen on the next turn
                events, self.pending = self.pending + events, []
                for event in events:
                    if event.startswith("drop "):
                        try:
                            self.dropped(event[5:])
                        except Exception as exc:
                            notify(f"{self.name}: {exc}")
                    elif self.shell is not None and not self.shell.run(f"{t.controller} ctl {event}"):
                        self.shell.close()
                        self.shell = GuestShell(self.sup)
                time.sleep(0.03)
        finally:
            if self.shell is not None:
                self.shell.close()
            if self.phone is not None:
                self.phone.close()
            self.sup.stop()


def cmd_app(args: argparse.Namespace) -> int:
    if args.log:
        os.makedirs(os.path.dirname(os.path.abspath(args.log)), exist_ok=True)
        fd = os.open(args.log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.dup2(fd, 1)
        os.dup2(fd, 2)
        os.close(fd)
    if not os.environ.get("DISPLAY"):
        notify("nbt-sim app needs a desktop with X11 or XWayland (no DISPLAY); without one: nbt-sim up --headless")
        return 2
    lock_dir = os.path.expanduser("~/.cache/nbt-sim")
    os.makedirs(lock_dir, exist_ok=True)
    lock = open(os.path.join(lock_dir, f"app-{args.target}.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        notify(f"The {NAMES.get(args.target, args.target)} is already open")
        return 1
    try:
        return App(args).run()
    except (RuntimeError, FileNotFoundError, TimeoutError) as exc:
        notify(f"{NAMES.get(args.target, args.target)}: {exc}")
        return 1
    except KeyboardInterrupt:
        return 0


DESKTOP_ENTRY = """[Desktop Entry]
Type=Application
Name={name}
Comment={comment}
Exec={exec_} app --target {target} --log {log}
Icon=nbtfoundry-simulator
Terminal=false
Categories=Development;Emulator;
StartupWMClass=nbt-sim-gpu
"""

ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect x="4" y="14" width="56" height="30" rx="4" fill="#1b1d21" stroke="#9aa3ad" stroke-width="2"/>
<rect x="9" y="19" width="46" height="20" rx="1" fill="#0c0d0f"/>
<rect x="13" y="23" width="24" height="5" rx="1" fill="#c43a0c"/>
<rect x="13" y="31" width="18" height="2" fill="#8d959e"/>
<circle cx="32" cy="53" r="7" fill="#2a2d33" stroke="#9aa3ad" stroke-width="2"/>
<circle cx="32" cy="53" r="2.5" fill="#9aa3ad"/>
</svg>
"""


def cmd_install_desktop(args: argparse.Namespace) -> int:
    """Menu entries for the units set up here, pointing at this checkout's bin/nbt-sim."""
    exec_ = os.path.join(paths.ROOT, "bin", "nbt-sim")
    if "/.worktrees/" in exec_:
        print(f"note: {exec_} is in a task worktree; run this from the main checkout for lasting entries")
    data = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    apps = os.path.join(data, "applications")
    icons = os.path.join(data, "icons", "hicolor", "scalable", "apps")
    os.makedirs(apps, exist_ok=True)
    os.makedirs(icons, exist_ok=True)
    with open(os.path.join(icons, "nbtfoundry-simulator.svg"), "w", encoding="utf-8") as fh:
        fh.write(ICON)
    entries = {
        "evo": ("NBT EVO simulator", "The NBT EVO head unit with its iDrive and NBT Manager"),
        "nbt": ("NBT simulator", "NBT head unit (x86) with NBT Manager"),
        "entrynav2": ("EntryNav2 simulator", "The EntryNav2 head unit with its iDrive"),
    }
    entries = {target: entry for target, entry in entries.items() if paths.has_image(target)}
    if not entries:
        print("no unit is set up yet: ./setup.sh")
        return 1
    for target, (name, comment) in entries.items():
        path = os.path.join(apps, f"nbtfoundry-simulator-{target}.desktop")
        log = os.path.expanduser(f"~/.cache/nbt-sim/app-{target}.log")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(DESKTOP_ENTRY.format(name=name, comment=comment, exec_=exec_, target=target, log=log))
        os.chmod(path, 0o755)
        print(f"{name}: {path}")
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", apps], check=False)
    return 0


def add_parsers(sub: argparse._SubParsersAction, common: argparse.ArgumentParser) -> None:
    pa = sub.add_parser("app", parents=[common], help="The simulator in a window, as a desktop application",
                        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    pa.add_argument("--release", help="NBT Manager release to install (default: the newest in "
                    "~/.cache/nbt-sim/releases; none: no manager)")
    pa.add_argument("--keep", action="store_true", help="Keep the previous run's disk (default: a clean unit)")
    pa.add_argument("--boot", action="store_true", help="Boot the unit, also when a start before has left it ready")
    pa.add_argument("--log", help="Write the output to this file (the menu entries do)")
    pa.set_defaults(func=cmd_app)
    pd = sub.add_parser("install-desktop", parents=[common],
                        help="Add the simulators to the desktop's application menu")
    pd.set_defaults(func=cmd_install_desktop)
