# SPDX-License-Identifier: MPL-2.0
"""`nbt-sim up` and `nbt-sim app`: a unit started, with its iDrive and NBT Manager, until its
window is closed, `nbt-sim down` or Ctrl+C.

A window shows the unit's screen; the keyboard and the mouse are the iDrive controller:

  Up / Down, mouse wheel      turn the knob
  Enter, Space, left click    press it, held as long as the key is
  Left / Right                tilt left / right (Shift+Up / Shift+Down: up / down)
  Backspace, Esc, right click BACK, held as long as the key is
  Home, M                     MENU
  O                           OPTION
  Ctrl + left click or drag   a finger on the touch screen (NBT EVO)

A release (.nbtr) dropped on the window is installed and iDrive started again with it.
An application package (.nbt) dropped on the window comes from a phone paired earlier
(the manager on the screen): confirm Install on the screen (Up, then Enter), as in a car.

--headless: no window. The commands of `nbt-sim --help` drive the unit, with or without one
(use.py). --detach returns once the unit is ready and leaves it running.

Each start is a clean unit (--keep: the disk of the run before). The first one boots it and saves
a snapshot of it with its screen up; the next ones go on from there, until the release, the image
or the simulator is another one (ready.py). --boot boots it all the same. The manager is the
newest one downloaded, or --release; on a disk that is kept, the one there.

`app` is what the desktop's menu entries start: `up` with a profile of its own, so both can run.

The unit's sound plays on the PC's default output. The guest keeps the PC's clock (no
instruction counting, unlike the gates), so sound plays at its pitch and speed; NBT_SIM_ICOUNT=0
counts instructions as the gates do.
"""
from __future__ import annotations

import argparse
import calendar
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import Optional

from . import drive, paths
from .manager import install_manager, installed_version, newest_release, release_info, ssh_rc
from .phone import SimPhone, install_package, wait_for
from .qemu import AlreadyRunning, SimSupervisor
from .ready import NAME as READY, ReadyStart
from .ssh_util import _make_askpass_env, _ssh_base_args, wait_for_ssh
from .targets import TargetSpec, get_target

NAMES = {"evo": "NBT EVO simulator", "nbt": "NBT simulator", "entrynav2": "EntryNav2 simulator"}
PROFILE, PORT = "app", 20  # the menu entries': beside `up`, its SSH port that much higher


windowed = False  # this process starts a unit in a window: a person is there


def notify(text: str) -> None:
    """Said in the terminal, and on the desktop for a start from the menu."""
    print(text, flush=True)
    if windowed and not sys.stdout.isatty() and shutil.which("notify-send"):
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


def state_path(sup: SimSupervisor) -> str:
    return os.path.join(sup.run_dir, "state.json")


class App:
    """One unit, from its start to its end. `headless`: without a window. `bare`: no more than
    the unit itself, without the picture (--no-gpu) or its SSH (--no-autostart-ssh)."""

    def __init__(self, target: TargetSpec, args: argparse.Namespace, profile: str, ssh_port: int) -> None:
        self.target = target
        self.name = NAMES.get(target.id, target.display_name)
        # Real time for a person: under load a counted clock runs slow, and sound with it.
        os.environ.setdefault("NBT_SIM_ICOUNT", "off")
        self.headless = args.headless
        self.bare = args.no_gpu or args.no_autostart_ssh
        self.sup = SimSupervisor(
            target=target, profile=profile, cache_root=args.cache_root, ssh_port=ssh_port,
            autostart_ssh=not args.no_autostart_ssh, fresh_overlay=not (args.keep or args.snapshot),
            enable_gpu=not args.no_gpu, headless_gpu=args.headless, window_title=f"{self.name} - starting",
        )
        self.linux = target.os == "linux"  # systemd starts its iDrive
        self.release: Optional[str] = None if args.release == "none" else (
            os.path.abspath(args.release) if args.release else newest_release(target.id))
        if args.release not in (None, "none") and not os.path.isfile(self.release or ""):
            raise RuntimeError(f"no such release: {self.release}")
        self.chosen = args.release is not None  # else what a kept disk has stays
        self.keep, self.snapshot = args.keep, args.snapshot
        self.ready = ReadyStart(self.sup, self.release)
        self.boot = args.boot or args.fresh
        self.pending: list[str] = []  # the window's, for the loop's first turn
        self.boots = 0  # as the loop knows them
        self.idrive = False
        self.phone: Optional[SimPhone] = None
        self.uploading = False
        self.version: Optional[str] = None
        self.shell: Optional[GuestShell] = None
        self.up = False
        self.closed: Optional[int] = None  # it is to end, with this exit code

    def note(self, ready: bool) -> None:
        """state.json: how the commands reach this unit."""
        sup = self.sup
        state = {
            "target": self.target.id, "profile": sup.profile, "ready": ready, "headless": self.headless,
            "manager": self.version or "", "supervisor": os.getpid(), "pid": sup.proc.pid if sup.proc else 0,
            "ssh_host": self.target.default_ssh_host, "ssh_port": sup.ssh_port, "phone_port": sup.phone_port,
            "qmp_sock": sup.qmp_sock, "gpu_sock": sup.gpu_sock if sup.enable_gpu else "",
            "shm_path": sup.shm_path, "serial_log": sup.serial_log_path,
        }
        with open(state_path(sup) + ".new", "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
        os.replace(state_path(sup) + ".new", state_path(sup))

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
            menu = "Multimedia" if self.target.id == "nbt" else "Media/Radio"
            return f"iDrive, {self.manager}" + (f" (MENU > {menu} > App Manager)" if self.version else "")
        if self.version:
            return f"{self.manager} (MENU opens and closes it: no iDrive in this image)"
        return "no iDrive in this image and no release: SSH only"

    def start_screen(self) -> None:
        if self.linux or self.idrive or self.version:
            self.title(f"starting {'iDrive' if self.linux or self.idrive else self.manager} ({self.manager})")
        drive.start_screen(self.sup, self.idrive, bool(self.version))
        self.title(self.shown)

    def upload(self, path: str) -> None:
        """An application package from the phone, on a thread of its own: the keys go on
        to the guest meanwhile, for Install on the review."""
        name = os.path.basename(path)
        try:
            if self.phone is None:
                self.phone = SimPhone(self.sup, key=os.path.join(self.sup.run_dir, "phone.pem"))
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
            if self.uploading:
                self.title(f"{os.path.basename(path)}: one package at a time")
            else:
                self.uploading = True
                threading.Thread(target=self.upload, args=(path,), daemon=True).start()
            return None
        if not path.endswith(".nbtr") or not os.path.isfile(path):
            self.title(f"not a manager release (.nbtr) or an application (.nbt): {os.path.basename(path)}")
            return None
        self.title(f"installing {os.path.basename(path)}, then the screen starts again")
        try:
            self.version = drive.install_release(self.sup, path, wait=False)
        except RuntimeError as exc:
            self.title(f"{exc} (still {self.version or 'no manager'})")
            return None
        self.boots = self.sup.boot_count()  # the EntryNav2's restart was ours
        self.title(self.shown)
        self.note(True)
        return self.version

    def window_open(self) -> bool:
        gpu = self.sup.gpu
        return gpu is not None and gpu.proc is not None and gpu.proc.poll() is None

    def window_ended(self) -> int:
        """The window closed by a person: 0; anything else is said."""
        rc = self.sup.gpu.proc.returncode if self.sup.gpu and self.sup.gpu.proc else 0
        if rc:
            notify(f"{self.name}: its picture stopped ({rc}): {self.sup.gpu.last_words()}")  # type: ignore[union-attr]
        return 1 if rc else 0

    def watch_window(self) -> None:
        """A window closed, or one that broke, while the unit still starts: all of it ends."""
        while not self.up:
            gpu = self.sup.gpu
            if gpu is not None and gpu.proc is not None and gpu.proc.poll() is not None and not self.sup.stopping:
                self.closed = self.window_ended()
                os.kill(os.getpid(), signal.SIGTERM)
                return
            time.sleep(0.1)

    def find_out(self) -> None:
        """What the running unit is: its iDrive, once SSH answers."""
        t = self.target
        if not wait_for_ssh(t.default_ssh_host, self.sup.ssh_port, t.default_ssh_user, t.default_ssh_password,
                            timeout=120.0):
            raise RuntimeError(f"the unit's SSH did not come up (log {self.sup.serial_log_path})")
        self.idrive = drive.has_idrive(self.sup)

    def there(self) -> Optional[str]:
        """The version of the manager on the unit's disk."""
        return (installed_version(self.sup) or "(an update not opened yet)") if drive.has_manager(self.sup) else None

    def disk_brought(self) -> bool:
        """EntryNav2: iDrive's plugin brings the manager's disk, a while after the unit is up; waited for.
        False: no plugin, so no manager either."""
        if not self.linux or self.sh(f"test -d {drive.PLUGIN}")[0] != 0:
            return False
        if not wait_for(lambda: not drive.idrive_died(self.sup), 90.0):
            raise RuntimeError("its iDrive did not start")
        wait_for(lambda: drive.has_manager(self.sup), 30.0)
        return True

    def set_clock(self) -> bool:
        now = calendar.timegm(time.localtime())  # the unit has no time zone: the PC's time of day
        return "ok" in self.sh(f"{self.target.controller} ctl clock {now}", timeout=30.0)[1].split()

    def go_on_from(self, name: str) -> None:
        """The unit as a snapshot of this profile has it."""
        self.sup.fresh_overlay, self.sup.snapshot = False, name
        self.sup.start()
        if not self.set_clock():  # it stands at the snapshot's time
            raise RuntimeError("the unit does not take the time")
        self.find_out()
        self.version = self.there()
        self.title(self.shown)

    def resume(self) -> bool:
        """The unit as the first start left it; False: there is none such, or it does not load."""
        if self.boot or self.keep or not self.ready.there():
            return False
        try:
            self.go_on_from(READY)
        except AlreadyRunning:
            raise
        except Exception as exc:
            print(f"no fast start: {exc}", flush=True)
            self.sup.stop()
            self.ready.forget()
            self.sup.fresh_overlay, self.sup.snapshot = True, ""
            return False
        return True

    def start(self) -> None:
        """The unit booted, the release installed, and all of it kept for the next start."""
        self.sup.start()
        self.note(False)
        self.title("booting")
        self.sup.wait_for_boot(min_count=1, timeout=180.0)
        if self.bare:
            return
        self.ready.booted()
        self.find_out()
        kept = self.disk_brought()
        self.version = self.there()
        if self.release and (self.chosen or not (self.version or kept)):
            self.version = self.install(self.release)
            if self.linux:  # its iDrive has started already, without it
                self.title(f"starting again with {self.manager}")
                drive.start_screen(self.sup, True, True)  # its log is there before iDrive loads the plugin
                self.ready.boot_picture = drive.restart_unit(self.sup)
        self.start_screen()
        if not (self.version or self.idrive or self.linux):
            return
        self.settle(save=not self.keep)

    def settle(self, save: bool = False) -> None:
        """Until the picture is up."""
        clock = self.set_clock()
        self.title(f"{self.manager}: getting ready, keys in a moment")
        try:
            up = self.ready.wait(90.0, self.window_open)
            if up and clock and save:
                self.ready.save()
                print("saved for the next start", flush=True)
        except Exception as exc:  # the next start boots again
            print(f"not saved for the next start: {exc}", flush=True)
        if self.window_open():
            # Keys pressed before iDrive was there are gone; a file dropped is not.
            self.pending += [e for e in self.sup.gpu.events() if e.startswith("drop ")]  # type: ignore[union-attr]
            self.title(self.shown)

    def came_back(self) -> None:
        """The unit restarted by itself (its own menu, the installer): its screen as at the start."""
        self.boots, self.up = self.sup.boot_count(), False
        threading.Thread(target=self.watch_window, daemon=True).start()
        self.note(False)
        self.title("starting again")
        if self.shell is not None:
            self.shell.close()
            self.shell = None
        try:
            self.find_out()
            if self.linux and not wait_for(lambda: not drive.idrive_died(self.sup), 90.0):
                raise RuntimeError("its iDrive did not start")
            self.disk_brought()
            self.version = self.there()
            self.ready.booted()
            self.start_screen()
            if self.version or self.idrive or self.linux:
                self.settle()
            self.shell = GuestShell(self.sup)
        except Exception as exc:
            if self.closed is None and self.sup.boot_count() == self.boots:  # else it restarts once more
                notify(f"{self.name}: it restarted, and its screen did not come back: {exc}")
        self.up = True
        self.note(True)

    def key(self, event: str) -> str:
        """What the unit's shell does for the window's event."""
        press = f"{self.target.controller} ctl {event}"
        if event.startswith("touch ") and self.target.id != "evo":
            return "true"  # no touch screen
        if self.linux or self.idrive or not self.version or event not in ("push down", "key menu down"):
            return press
        # Without an iDrive to go back to, the screen is black once the manager is closed.
        return f"if test -e {drive.LIVE}; then {press}; else {drive.START_NBT}; fi"

    def loop(self) -> int:
        """The window's input goes to the unit, until one of them ends."""
        while True:
            if self.closed is not None:
                return self.closed
            if self.sup.proc is None or self.sup.proc.poll() is not None:
                if self.sup.proc is not None and self.sup.proc.returncode == 0:
                    print("stopped", flush=True)  # nbt-sim down, or the unit switched itself off
                    return 0
                notify(f"{self.name}: the emulator stopped (log {self.sup.serial_log_path})")
                return 1
            if not self.bare and self.sup.boot_count() != self.boots:
                self.came_back()
                continue
            gpu = self.sup.gpu
            if gpu is None:  # --no-gpu
                time.sleep(0.5)
                continue
            if not self.window_open():
                return self.window_ended()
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
                elif self.shell is not None and not self.shell.run(self.key(event)):
                    self.shell.close()
                    self.shell = GuestShell(self.sup)
            time.sleep(0.2 if self.headless else 0.03)

    def run(self) -> int:
        # Stopped from outside (Ctrl+C, a logout, a closed terminal, kill): the emulator stops with it, as on
        # closing. The exit may be lost in what runs then (a clean-up, a call that failed): the loop looks too.
        def ended(number: int, frame: object) -> None:
            signal.signal(number, signal.SIG_IGN)  # once: what follows is the stop itself
            if self.closed is None:
                self.closed = 0 if number == signal.SIGINT else 128 + number
            sys.exit(self.closed)

        for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(signum, ended)
        t = self.target
        threading.Thread(target=self.watch_window, daemon=True).start()
        try:
            if self.snapshot:
                self.go_on_from(self.snapshot)
            elif self.bare or not self.resume():
                self.start()
            if not self.bare:
                if self.sh(f"test -x {t.controller}")[0] == 0:
                    self.shell = GuestShell(self.sup)
                else:
                    self.title(f"{self.manager}: no controller in this image (no keys)")
            elif self.sup.autostart_ssh:
                self.find_out()
            self.up, self.boots = True, self.sup.boot_count()
            self.note(True)
            print(f"SSH: {t.default_ssh_host}:{self.sup.ssh_port} ({t.default_ssh_user}); "
                  f"serial log {self.sup.serial_log_path}", flush=True)
            print(f"{t.display_name} [{self.sup.profile}] ready", flush=True)
            return self.loop()
        finally:
            ran, self.up = self.up and not self.bare, True
            if self.shell is not None:
                self.shell.close()
            if self.phone is not None:
                self.phone.close()
            ours = self.sup.proc is not None or self.sup.gpu is not None
            if ran and self.sup.proc is not None and self.sup.proc.poll() is None:
                drive.flush(self.sup)  # for --keep
            self.sup.stop()
            if ours and os.path.exists(state_path(self.sup)):
                os.unlink(state_path(self.sup))


def log_to(path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    os.close(fd)


def detach(args: argparse.Namespace, sup: SimSupervisor) -> int:
    """The unit started by a process of its own; back once it is ready."""
    if sup.is_running():
        raise AlreadyRunning(f"it is already running (profile {sup.profile})")
    os.makedirs(sup.run_dir, exist_ok=True)
    log = args.log or os.path.join(sup.run_dir, "up.log")
    given = [word for word in args.argv if word not in ("-d", "--detach")]
    command = [sys.executable, os.path.join(paths.ROOT, "bin", "nbt-sim"), *given]
    if not args.log:
        command += ["--log", log]
    proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True)
    while proc.poll() is None:
        try:
            with open(state_path(sup), encoding="utf-8") as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            state = {}
        if state.get("supervisor") == proc.pid and state.get("ready"):
            print(f"{sup.target.display_name} [{sup.profile}] ready: "
                  f"NBT Manager {state.get('manager') or 'not installed'}, SSH {state['ssh_port']}, log {log}")
            return 0
        time.sleep(0.1)
    with open(log, encoding="utf-8", errors="replace") as fh:
        print(fh.read()[-2000:].strip(), file=sys.stderr)
    return proc.returncode or 1


def cmd_up(args: argparse.Namespace) -> int:
    global windowed
    windowed = not (args.headless or args.no_gpu)
    target = get_target(args.target)
    name = NAMES.get(target.id, target.display_name)
    menu = args.subcmd == "app"
    profile = args.profile or (PROFILE if menu else "stock")
    ssh_port = args.ssh_port or target.default_ssh_port + (PORT if menu else 0)
    if not args.headless and not args.no_gpu and not os.environ.get("DISPLAY"):
        notify("No desktop to open a window on (no DISPLAY: X11 or XWayland). Without a window: nbt-sim up --headless")
        return 2
    image = SimSupervisor(target, profile=profile, cache_root=args.cache_root).cache_dir
    if os.path.isdir(image) and not paths.image_is_current(image):
        notify(f"{name}: its image is not of this version of the simulator, some of it may not work. Update it: ./setup.sh")
    try:
        if args.detach:
            return detach(args, SimSupervisor(target, profile=profile, cache_root=args.cache_root, ssh_port=ssh_port))
        if args.log:
            sup = SimSupervisor(target, profile=profile, cache_root=args.cache_root)
            if not sup.is_running():  # else it is the log of the one that runs
                log_to(args.log)
        return App(target, args, profile, ssh_port).run()
    except AlreadyRunning as exc:
        notify(f"{name}: {exc}. Stop it: nbt-sim down --target {target.id} --profile {profile}")
        return 1
    except (RuntimeError, OSError, TimeoutError) as exc:
        notify(f"{name}: {exc}")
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
    for name, text in (("up", "Start a unit with its iDrive and NBT Manager, in a window or --headless"),
                       ("app", "The same for the desktop's menu entries")):
        p = sub.add_parser(name, parents=[common], help=text, description=__doc__,
                           formatter_class=argparse.RawDescriptionHelpFormatter)
        p.add_argument("--headless", action="store_true", help="no window")
        p.add_argument("-d", "--detach", action="store_true", help="return when the unit is ready; it goes on running")
        p.add_argument("--release", help="NBT Manager release to install (default: the newest downloaded; "
                       "none: no manager)")
        p.add_argument("--keep", action="store_true", help="go on with the disk of the run before (default: a clean unit)")
        p.add_argument("--boot", action="store_true", help="boot the unit, also when a start before has left it ready")
        p.add_argument("--snapshot", default="", help="go on from this snapshot (nbt-sim snapshot save)")
        p.add_argument("--profile", default="", help="its own disk and snapshots, to run several of a unit at once "
                       f"(default: {'app' if name == 'app' else 'stock'}; each needs its --ssh-port)")
        p.add_argument("--ssh-port", type=int, default=0, help="default: 2222, 2223 or 2227 by unit, app: 20 more")
        p.add_argument("--log", help="write the output to this file (the menu entries do)")
        p.add_argument("--no-autostart-ssh", action="store_true", help="the bare unit, SSH closed as in a car")
        p.add_argument("--no-gpu", action="store_true", help="the bare unit without its picture")
        p.add_argument("--fresh", action="store_true", help=argparse.SUPPRESS)  # up to 0.3: now the default
        p.set_defaults(func=cmd_up)
    pd = sub.add_parser("install-desktop", parents=[common],
                        help="Add the simulators to the desktop's application menu")
    pd.set_defaults(func=cmd_install_desktop)
