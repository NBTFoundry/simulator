# SPDX-License-Identifier: MPL-2.0
"""`nbt-sim app`: the simulator as a desktop application.

One window shows the unit's screen. The Evo target with the unit's iDrive (the full
image) starts iDrive with NBT Manager installed in it; without iDrive (the minimal
image, NBT) the manager is shown on its own; the EntryNav2 shows its iDrive. The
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
previous run's disk).

The unit's sound plays on the host's default output (NBT EVO with iDrive: sim-ioamp).
The guest keeps the host's clock (no instruction counting, unlike the gates), so sound
plays at its pitch and speed; NBT_SIM_ICOUNT=0 counts instructions as the gates do.
"""
from __future__ import annotations

import argparse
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
from .manager import LAUNCHER, bootstrap_manager, newest_release, release_info, ssh_rc, update_manager
from .phone import SimPhone, install_package
from .qemu import SimSupervisor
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
        self.linux = self.target.os == "linux"  # it starts its iDrive itself; no NBT Manager runs there yet
        self.release: Optional[str] = None if args.release == "none" or self.linux else (
            os.path.abspath(args.release) if args.release else newest_release(x86=self.target.id == "nbt"))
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
        _, fields, _ = release_info(release)
        version = fields.get("version", "?")
        self.title(f"installing NBT Manager {version}")
        if self.target.id == "evo":
            self.sh(f"mount -uw {self.target.hmi_partition}")
        if self.sh(f"test -e {LAUNCHER}")[0] == 0:
            # Installed already: the installer's Update.
            rc, out, err = update_manager(self.sup, release)
        else:
            rc, out, err = bootstrap_manager(self.sup, release, release, timeout=300.0)
            if rc != 0 or "INSTALLED" not in out:
                raise RuntimeError(f"NBT Manager {version} not installed: {(out + err).strip()[:200]}")
            rc, out, err = self.sh(f"{LAUNCHER} --refresh-setup", timeout=300.0)
        if rc != 0 or "REFRESHED" not in out:
            raise RuntimeError(f"NBT Manager {version}: set-up failed: {(out + err).strip()[:200]}")
        return version

    def start_screen(self, version: Optional[str]) -> None:
        manager = f"NBT Manager {version}" if version else "no NBT Manager"
        if self.linux:
            self.title("iDrive (its menu comes in about 20 s)")
        elif self.idrive:
            self.title(f"starting iDrive ({manager})")
            self.sh("rm -f /tmp/hmi.log; ( ( exec </dev/null >/tmp/hmi.log 2>&1; sim-hmi; echo rc=$? ) & ); echo STARTED")
            self.title(f"iDrive, {manager} (MENU > Media/Radio > App Manager)")
        elif version:
            self.title(f"starting {manager}")
            self.sh(f"rm -f /dev/shmem/nbt-manager-hmi; ({LAUNCHER} --open >/tmp/mgr.log 2>&1 &); echo STARTED")
            deadline = time.monotonic() + 60.0
            while time.monotonic() < deadline and self.sh("test -e /dev/shmem/nbt-manager-gui-live")[0] != 0:
                time.sleep(1.0)
            # What the plugin writes when iDrive opens the manager's entry.
            self.sh("umask 077; cat > /dev/shmem/nbt-manager-hmi && chmod 600 /dev/shmem/nbt-manager-hmi",
                    stdin_data=b"1 show\n")
            self.title(manager)
        else:
            self.title("no iDrive in this image and no release: SSH only")

    def stop_screen(self) -> None:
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
        if self.linux:
            self.title("NBT Manager does not run on this unit yet")
            return None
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
            self.start_screen(self.version)
            self.title(f"{exc} (still {self.version or 'no manager'})")
            return None
        self.start_screen(self.version)
        return self.version

    def run(self) -> int:
        # Stopped from outside (a logout, kill): the emulator stops with it, as on closing.
        signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(143))
        self.sup.start()
        try:
            self.title("booting")
            self.sup.wait_for_boot(min_count=1, timeout=180.0)
            t = self.target
            if not wait_for_ssh(t.default_ssh_host, self.sup.ssh_port, t.default_ssh_user, t.default_ssh_password,
                                timeout=120.0):
                raise RuntimeError("the guest's SSH did not come up")
            self.idrive = self.sh("test -x /opt/hmi/bin/HmiMain3D && test -f /etc/someip/someip.conf")[0] == 0
            self.version = self.install(self.release) if self.release else None
            self.start_screen(self.version)
            controller = self.sh(f"test -x {t.controller}")[0] == 0
            self.shell = GuestShell(self.sup) if controller else None
            if not controller:
                self.title(f"NBT Manager {self.version}: no controller in this image (no keys)"
                           if self.version else "no controller in this image")
            print(f"SSH: {t.default_ssh_host}:{self.sup.ssh_port} ({t.default_ssh_user}); "
                  f"serial log {self.sup.serial_log_path}", flush=True)
            while True:
                gpu = self.sup.gpu
                if gpu is None or gpu.proc is None or gpu.proc.poll() is not None:
                    return 0  # the window was closed
                if self.sup.proc is None or self.sup.proc.poll() is not None:
                    notify(f"{self.name}: the emulator stopped (log {self.sup.serial_log_path})")
                    return 1
                try:
                    events = gpu.events()
                except OSError:
                    events = []  # the window is closing: seen on the next turn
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
    pa.add_argument("--log", help="Write the output to this file (the menu entries do)")
    pa.set_defaults(func=cmd_app)
    pd = sub.add_parser("install-desktop", parents=[common],
                        help="Add the simulators to the desktop's application menu")
    pd.set_defaults(func=cmd_install_desktop)
