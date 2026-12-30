# SPDX-License-Identifier: MPL-2.0
"""A running unit used as a driver uses it, with the controller: iDrive started and left, NBT
Manager opened from its entry, an application opened and left. For the window (app.py), the
commands (use.py), and the gates."""
from __future__ import annotations

import contextlib
import os
import re
import subprocess
import tempfile
import time
from typing import Callable, Iterator, Optional

from .gpu import gpu_rpc
from .manager import LAUNCHER, install_manager, ssh_rc
from .phone import ctl, wait_for
from .qemu import SimSupervisor

ROOT = "/var/opt/nbt-manager"
DEBUG_LOG = f"{ROOT}/manager/debug.log"  # the manager writes it when it is there
PLUGIN = "/opt/hmi/data/ro/Plugins/NbtManager"  # the EntryNav2's
IDRIVE_STARTS = f"{ROOT}/state/manager/idrive-start"  # iDrive's last starts, for the plugin's guard
LIVE = "/dev/shmem/nbt-manager-gui-live"  # there while the manager's screen is
SIGNAL = "/dev/shmem/nbt-manager-hmi"  # what the plugin tells it (NBT: we do)
SHORTCUTS, SHORTCUT = f"{ROOT}/manager/shortcuts", "/dev/shmem/nbt-manager.shortcut"
# iDrive's states: its main menu, and the menu (its first entry) that lists the manager.
MAIN_MENU, MEDIA = {"evo": 3, "nbt": 858}, {"evo": 20, "nbt": 617}
ENTRY_NBT = 4465  # the focus id NBT's iDrive gives to every entry an application adds to that menu
CONTEXT = re.compile(r"StateID=(\d+), FocusIndex=(\d+), ListIndex=(\d+)")
SCREEN = re.compile(r"gui\[\d+\] screen \S+ -> ([^\s:]+)")  # the manager's log on what it shows
ENTRY = re.compile(r"Assigned new FID (\d+) for <app 'NbtManager', RemoteId: 1>")
IDRIVE_NEEDS = {"evo": "/etc/someip/someip.conf", "nbt": "/opt/sys/lib/libsys_data_prj_nbt_systemsettings_srvconf.so"}
HOST = re.compile(r"/worker --(host|service)(?:-auto)? (\S+)")  # what the manager runs an application under
ENTRY_SEARCH = 180.0  # an application that still holds iDrive takes the knob: do not turn for long

# NBT without its iDrive: the manager's own start (at the unit's priority, SSH's is above it), and
# what its plugin says when it is opened.
GUI_NBT = (f"rm -f {SIGNAL}; (on -p 10 {LAUNCHER} --open >/tmp/mgr.log 2>&1 &); i=0; "
           f"while test ! -e {LIVE} -a $i -lt 100; do sleep 0.2; i=$((i+1)); done")
START_NBT = f"{GUI_NBT}; umask 077; echo \"1 show\" > {SIGNAL}; test -e {LIVE}"


def has_idrive(sup: SimSupervisor) -> bool:
    """The unit's image was made from all that iDrive needs."""
    return sup.target.os == "linux" or \
        ssh_rc(sup, f"test -x /opt/hmi/bin/HmiMain3D && test -f {IDRIVE_NEEDS[sup.target.id]}")[0] == 0


def idrive_died(sup: SimSupervisor) -> bool:
    """The unit has an iDrive and it does not run (any more)."""
    if sup.target.os == "linux":
        return ssh_rc(sup, "pidof HmiMain3D")[0] == 1
    rc, listing, _ = ssh_rc(sup, "pidin ar", timeout=60.0)
    return rc == 0 and "HmiMain3D" not in listing and has_idrive(sup)


@contextlib.contextmanager
def saying_when_idrive_died(sup: SimSupervisor) -> Iterator[None]:
    """What does not work because iDrive is gone says so."""
    try:
        yield
    except RuntimeError as exc:
        if idrive_died(sup):
            raise RuntimeError(f"{exc}\nThis unit's iDrive has stopped (nbt-sim log idrive, nbt-sim log manager): "
                               "nbt-sim down, then up") from exc
        raise


def has_manager(sup: SimSupervisor) -> bool:
    return ssh_rc(sup, f"test -e {LAUNCHER}")[0] == 0


def start_screen(sup: SimSupervisor, idrive: bool, manager: bool) -> None:
    """iDrive, or on a unit without one the manager by itself, started as the unit does (the
    EntryNav2's starts with the unit)."""
    if manager:
        ssh_rc(sup, f"umask 077; test -e {DEBUG_LOG} || : > {DEBUG_LOG}")
    if sup.target.os == "linux":
        return
    if idrive:
        ssh_rc(sup, "rm -f /tmp/hmi.log; ( ( exec </dev/null >/tmp/hmi.log 2>&1; sim-hmi; echo rc=$? ) & ); echo STARTED")
    elif manager:
        start_gui(sup)


def stop_screen(sup: SimSupervisor) -> None:
    ssh_rc(sup, f"slay -s TERM HmiMain3D nbt-manager-launcher nbt-manager-gui 2>/dev/null; rm -f {SIGNAL}; true")
    time.sleep(3.0)
    # Stopped on purpose: for the plugin's guard over iDrive's starts this one was no crash.
    ssh_rc(sup, f"slay -s KILL HmiMain3D 2>/dev/null; rm -f {IDRIVE_STARTS}; true")


def flush(sup: SimSupervisor) -> None:
    """What the unit has written is on its disk: it is about to be switched off. The unit's `sync`
    returns before QNX has written all of it, so its writes are waited for, 3 s at most."""
    def writes() -> int:
        with sup.qmp(5.0) as q:
            return sum(disk["stats"]["wr_operations"] for disk in q.execute("query-blockstats"))

    try:
        ssh_rc(sup, "sync", timeout=5.0)
        last, since, end = writes(), time.monotonic(), time.monotonic() + 3.0
        while time.monotonic() < min(end, since + 0.3):
            time.sleep(0.05)
            now = writes()
            if now != last:
                last, since = now, time.monotonic()
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        pass  # it does not answer any more


def what_runs(sup: SimSupervisor) -> str:
    """iDrive's own output, the end of its trace and the unit's threads, for a screen that stayed black."""
    threads = "top -b -n 1" if sup.target.os == "linux" else "pidin -f anpJB; pidin -f a arg; pidin times"
    try:
        return ssh_rc(sup, f"cat /tmp/hmi.log; echo; echo == trace; cat /tmp/hmi-trace.log; echo; echo == threads; {threads}",
                      timeout=60.0)[1]
    except (OSError, subprocess.SubprocessError) as exc:
        return f"the unit does not say: {exc}"


def _picture(sup: SimSupervisor) -> list[bytes]:
    from .ready import ReadyStart

    return ReadyStart(sup, None).picture()


def restart_unit(sup: SimSupervisor) -> list[bytes]:
    """The EntryNav2 switched off and on, until its iDrive starts; the picture before it draws."""
    boot_id = "cat /proc/sys/kernel/random/boot_id"
    before = ssh_rc(sup, boot_id)[1]
    try:
        ssh_rc(sup, "sync; reboot -f", timeout=5.0)
    except subprocess.TimeoutExpired:
        pass  # it takes the connection with it

    def back() -> bool:
        try:
            rc, now, _ = ssh_rc(sup, f"pidof HmiMain3D >/dev/null && {boot_id}", timeout=5.0)
        except subprocess.TimeoutExpired:
            return False
        return rc == 0 and now != before

    if not wait_for(back, 120.0, 0.25):
        raise RuntimeError(f"the unit did not come back from its restart (log {sup.serial_log_path})")
    return _picture(sup)


def install_release(sup: SimSupervisor, release: str, wait: bool = True) -> str:
    """A release put on a unit that runs, and its screen started again with it, also when the unit
    refuses it; its version. `wait`: until the picture is up."""
    if sup.target.os == "linux":  # its iDrive lists the manager after a restart of the whole unit only
        if gui_live(sup):  # it refuses another one's work meanwhile
            ctl(sup, "key menu")
            wait_for(lambda: not gui_live(sup), 20.0)
        version = install_manager(sup, release)
        start_screen(sup, True, True)
        standby = restart_unit(sup)
        if wait:
            wait_ready(sup, standby)
        return version
    idrive = has_idrive(sup)
    stop_screen(sup)
    standby = _picture(sup)
    try:
        return install_manager(sup, release)
    finally:
        there = has_manager(sup)
        start_screen(sup, idrive, there)
        if wait and (idrive or there):
            wait_ready(sup, standby)


def wait_ready(sup: SimSupervisor, standby: list[bytes], timeout: float = 180.0) -> None:
    """The picture is another one than `standby`, and still."""
    from .ready import ReadyStart

    ready = ReadyStart(sup, None)
    ready.boot_picture = standby
    if not ready.wait(timeout, lambda: True):
        raise RuntimeError(f"the screen did not settle within {timeout:.0f} s (nbt-sim screenshot, nbt-sim log idrive)")


# --- the manager's screen ---

def gui_live(sup: SimSupervisor) -> bool:
    return ssh_rc(sup, f"test -e {LIVE}")[0] == 0


def manager_log(sup: SimSupervisor) -> str:
    """The manager's log, with the part it has put away: it begins a new one now and then."""
    return ssh_rc(sup, f"cat {DEBUG_LOG}.1 {DEBUG_LOG} 2>/dev/null", timeout=60.0)[1]


def log_end(sup: SimSupervisor) -> str:
    """The last line of the manager's log ("" none), for log_since()."""
    lines = ssh_rc(sup, f"cat {DEBUG_LOG} 2>/dev/null", timeout=60.0)[1].splitlines() or manager_log(sup).splitlines()
    return lines[-1] if lines else ""


def after_line(log: str, line: str) -> str:
    """What follows `line` in the log; all of it when the line is no longer there."""
    return log.rpartition(line)[2] if line else log


def log_since(sup: SimSupervisor, end: str) -> str:
    """What the manager's log says since log_end(), also when a new one was begun meanwhile."""
    log = ssh_rc(sup, f"cat {DEBUG_LOG} 2>/dev/null", timeout=60.0)[1]
    return after_line(log if end and end in log else manager_log(sup), end)


def shown_screen(sup: SimSupervisor) -> str:
    """The manager's screen, as its log says ("" before the first change)."""
    found = SCREEN.findall(ssh_rc(sup, f"cat {DEBUG_LOG}", timeout=60.0)[1]) or SCREEN.findall(manager_log(sup))
    return found[-1] if found else ""


def back_to_apps(sup: SimSupervisor) -> bool:
    """The manager's Apps list on the screen, where an uploaded package's review shows: BACK
    until its log says so (one more would close it)."""
    for _ in range(5):
        here = shown_screen(sup) or "apps"
        if here == "apps":
            return True
        ctl(sup, "key back")
        wait_for(lambda: shown_screen(sup) != here, 5.0, 0.5)
    return shown_screen(sup) == "apps"


def hmi_signal(sup: SimSupervisor, text: bytes) -> None:
    """NBT: what the plugin writes when iDrive opens or leaves the manager's entry."""
    ssh_rc(sup, f"umask 077; cat > {SIGNAL} && chmod 600 {SIGNAL}", stdin_data=text)


def start_gui(sup: SimSupervisor, show: bool = True) -> None:
    """NBT: the manager on the screen (`show` False: started, not shown yet)."""
    if ssh_rc(sup, START_NBT if show else f"{GUI_NBT}; test -e {LIVE}", timeout=60.0)[0]:
        said = "\n".join(ssh_rc(sup, "cat /tmp/mgr.log; pidin ar; sloginfo", timeout=60.0)[1:])
        raise RuntimeError(f"the manager's screen did not come up:\n{said[-3000:]}")


def stop_gui(sup: SimSupervisor) -> None:
    ssh_rc(sup, f"slay -s TERM nbt-manager-launcher nbt-manager-gui 2>/dev/null; rm -f {SIGNAL}; true")
    wait_for(lambda: not gui_live(sup), 10.0)


# --- iDrive (NBT EVO's and NBT's say where their focus is) ---

def context(sup: SimSupervisor) -> Optional[tuple[int, ...]]:
    """iDrive's screen (state) and focus, as its trace last said (not on the EntryNav2)."""
    found = CONTEXT.search(ssh_rc(sup, "cat /tmp/hmi-context", timeout=60.0)[1])
    return tuple(int(x) for x in found.groups()) if found else None


def state(sup: SimSupervisor) -> int:
    return (context(sup) or (0,))[0]


def entry_of(sup: SimSupervisor) -> int:
    """The focus id iDrive gave the manager's entry in Media/Radio (NBT: Multimedia)."""
    if sup.target.id == "nbt":
        return ENTRY_NBT
    found: list[str] = []

    def listed() -> bool:
        found[:] = ENTRY.findall(ssh_rc(sup, "cat /tmp/hmi-trace.log", timeout=300.0)[1])
        return bool(found)

    if not wait_for(listed, 30.0, 1.0):  # it lists applications a while after its picture is up
        raise RuntimeError("iDrive did not list the manager's entry")
    return int(found[-1])


def main_menu(sup: SimSupervisor) -> None:
    """iDrive's main menu, from wherever it is, the cursor on its first entry."""
    if sup.target.os == "linux":
        return _first_tile(sup)
    for _ in range(4):
        if state(sup) == MAIN_MENU[sup.target.id]:
            ctl(sup, "turn -6")
            time.sleep(1.5)
            return
        ctl(sup, "key menu")
        wait_for(lambda: state(sup) == MAIN_MENU[sup.target.id], 8.0)
    raise RuntimeError(f"iDrive does not go to its main menu (it is at {context(sup)})")


def _open_qnx(sup: SimSupervisor, entry: int, before_press: Callable[[], None]) -> None:
    menu = MEDIA[sup.target.id]
    # From the main menu again when the press led elsewhere: iDrive that builds its menus anew (its
    # language was just changed) loses the turn to the first entry, and the knob then looked for the
    # manager's entry in another menu for three minutes (release check, 28 Dec 2026).
    for _ in range(3):
        if state(sup) != menu:
            main_menu(sup)
        for _ in range(3):  # the main menu's first entry; a press in its overview only leaves that
            if state(sup) == menu:
                break
            ctl(sup, "push")
            wait_for(lambda: state(sup) == menu, 20.0)
        if state(sup) == menu:
            break
    else:
        raise RuntimeError(f"iDrive's menu with the manager's entry was not reached (iDrive at {context(sup)})")

    def on_entry() -> bool:
        step, still, end = 1, 0, time.monotonic() + ENTRY_SEARCH
        if entry == ENTRY_NBT:  # the first one with it: App shortcuts follow, with the same id
            ctl(sup, "turn -12")
            time.sleep(1.5)
        while time.monotonic() < end:
            here = context(sup)
            if here and here[0] == menu and here[1] == entry:
                return True
            ctl(sup, f"turn {step}")
            still = 0 if wait_for(lambda: context(sup) != here, 10.0, 1.0) else still + 1
            if still == 2:  # an end of the list (one turn may be lost): the other way
                step, still = -step, 0
            time.sleep(0.5)  # the focus settles
        return False

    for _ in range(3):  # a press while iDrive still settles (an application just ended) is lost
        if not on_entry():
            raise RuntimeError(f"the knob did not reach the manager's entry {entry} (iDrive at {context(sup)})")
        before_press()
        ctl(sup, "push")
        if wait_for(lambda: gui_live(sup), 30.0):
            time.sleep(5.0)
            return
    raise RuntimeError(f"the manager did not open from iDrive's entry (iDrive at {context(sup)})")


FIRST_TILE = (96, 62, 99, 116)  # the left edge of the main menu's, on the EntryNav2's panel


def cursor_edge(sup: SimSupervisor, box: tuple[int, int, int, int]) -> bool:
    """The panel's box (left, top, right, bottom) is the bright edge of iDrive's cursor. (The rest
    of the cursor fades in, and sometimes stays dark after quick turns.)"""
    with tempfile.TemporaryDirectory(prefix="nbt-sim-look-") as folder:
        path = os.path.join(folder, "screen.bmp")
        gpu_rpc(sup.gpu_sock, {"cmd": "screenshot", "path": path})
        with open(path, "rb") as fh:
            bmp = fh.read()
    start = int.from_bytes(bmp[10:14], "little")
    width, height = (int.from_bytes(bmp[at:at + 4], "little", signed=True) for at in (18, 22))
    points = [(x, y) for y in range(box[1], box[3], 4) for x in range(box[0], box[2])]
    found = 0
    for x, y in points:
        at = start + 4 * (width * (y if height < 0 else height - 1 - y) + x)
        blue, green, red = bmp[at:at + 3]
        found += red > 170 and 40 < green < 200 and blue < 60
    return found > 0.8 * len(points)


def _first_tile(sup: SimSupervisor) -> None:
    """The EntryNav2's main menu with the cursor on its first tile. MENU in the main menu opens an
    overview of it, which MENU leaves."""
    for _ in range(4):
        ctl(sup, "turn -6")  # any tile stands in the first one's place while the cursor is on it
        time.sleep(1.5)
        if cursor_edge(sup, FIRST_TILE):
            return
        ctl(sup, "key menu")
        time.sleep(2.0)
    raise RuntimeError("iDrive does not go to its main menu")


def _open_entrynav2(sup: SimSupervisor, before_press: Callable[[], None]) -> None:
    """Media/Radio, the main menu's first tile; App Manager is its third row, or a later one when
    the unit has more sources. iDrive does not say where its cursor is: each row is tried, until
    the plugin says that it was chosen. One that iDrive loaded without a debug log (the installer's
    does not switch it on) says nothing: its screen comes, or does not."""
    before, patience = log_end(sup), 5.0 if "plugin" in manager_log(sup) else 20.0

    def chosen() -> bool:
        return "entry selected" in log_since(sup, before) or gui_live(sup)

    for _ in range(2):
        _first_tile(sup)
        ctl(sup, "push")
        time.sleep(3.0)
        ctl(sup, "turn -8")  # iDrive keeps the cursor where it was: the top, then the second row
        time.sleep(0.5)
        ctl(sup, "turn 1")
        for _ in range(4):
            ctl(sup, "turn 1")
            time.sleep(1.0)
            before_press()
            ctl(sup, "push")
            if wait_for(chosen, patience):
                if wait_for(lambda: gui_live(sup), 40.0):
                    time.sleep(2.0)
                    return
                raise RuntimeError("iDrive's entry was chosen, the manager's screen did not come up (nbt-sim log manager)")
            ctl(sup, "key back")
            time.sleep(2.0)
    raise RuntimeError("the manager did not open from iDrive's Media/Radio menu")


def open_manager(sup: SimSupervisor, entry: int = 0, before_press: Callable[[], None] = lambda: None) -> None:
    """The manager on the screen, opened from its entry in iDrive with the controller (NBT
    without its iDrive: by itself). `entry`: its focus id when known (NBT EVO)."""
    if gui_live(sup):
        return
    if sup.target.os == "linux":
        _open_entrynav2(sup, before_press)
    elif entry or has_idrive(sup):
        _open_qnx(sup, entry or entry_of(sup), before_press)
    else:
        stop_gui(sup)
        before_press()
        start_gui(sup)
        time.sleep(2.0)


# --- applications ---

def installed(sup: SimSupervisor) -> list[str]:
    """The ids of the installed applications."""
    return sorted(name for name in ssh_rc(sup, f"ls {ROOT}/apps 2>/dev/null")[1].split() if not name.startswith("."))


class Behind(RuntimeError):
    """The application runs, and is not on the screen."""


def open_app(sup: SimSupervisor, app: str) -> None:
    """An installed application started, as from an App shortcut: the manager opens and starts it
    (one that runs already comes back)."""
    there = installed(sup)
    if app not in there:
        raise RuntimeError(f"{app} is not installed (there: {' '.join(there) or 'none'})")
    runs = running(sup, app)
    if runs and gui_live(sup):  # over the manager's screen: it is the one shown
        return
    if gui_live(sup):  # it starts an application as it opens
        for _ in range(3):  # a press just after an application ended can be lost
            ctl(sup, "key menu")
            if wait_for(lambda: not gui_live(sup), 7.0):
                break
        else:
            raise RuntimeError("the manager does not close: leave what runs first")
        time.sleep(1.0)

    def ask() -> None:
        rc, out, err = ssh_rc(sup, f"{LAUNCHER} --shortcut1", timeout=30.0)
        if rc:
            raise RuntimeError(f"{app}: the manager's shortcut failed: {(out + err).strip()[:200]}")

    with _shortcut1(sup, app):
        _press(sup, app, runs, ask)


@contextlib.contextmanager
def _shortcut1(sup: SimSupervisor, app: str) -> Iterator[None]:
    """App shortcut 1 is this application until it is there, then as it was: a press while the manager's door
    job runs is handled, and its application looked up, only as the manager opens."""
    kept = ssh_rc(sup, f"cat {SHORTCUTS} 2>/dev/null")
    ssh_rc(sup, f"umask 077; cat > {SHORTCUTS}", stdin_data=f"{app}\n\n\n".encode())
    try:
        yield
    finally:
        if kept[0] == 0:
            ssh_rc(sup, f"cat > {SHORTCUTS}", stdin_data=kept[1].encode())
        else:
            ssh_rc(sup, f"rm -f {SHORTCUTS}")


def _press(sup: SimSupervisor, app: str, runs: bool, ask: Callable[[], None]) -> None:
    if runs:
        ask()
        # The plugin opens the manager for a record it finds after the entry's press, and the manager shows the application.
        if ssh_rc(sup, f"cat {SHORTCUT} 2>/dev/null")[1].split()[1:] == ["start", app]:
            open_manager(sup, before_press=ask)
        elif not wait_for(lambda: gui_live(sup), 8.0):  # up to NBT Manager 0.54.2
            raise Behind(f"{app} runs behind iDrive, and its App shortcut does not put it on the screen: open the manager "
                         "and choose it there")
        return
    open_manager(sup, before_press=ask)
    if not wait_for(lambda: running(sup, app), 25.0):
        said = ssh_rc(sup, f"cat {ROOT}/state/{app}/output.log 2>/dev/null")[1].strip().splitlines()
        raise RuntimeError(f"{app} did not start (nbt-sim log {app}; nbt-sim log manager)"
                           + "".join(f"\n  {line}" for line in said[-3:]))


def running(sup: SimSupervisor, app: str) -> bool:
    """Whether the application is there: a process of it, its background service apart."""
    return listed_running(ssh_rc(sup, "ps -ef" if sup.target.os == "linux" else "pidin -f a arg", timeout=60.0)[1], app)


def listed_running(listing: str, app: str) -> bool:
    """`running`, from the unit's list of processes. A background service is the same program, meant to
    run unseen: with one there, the application runs when the manager's `worker --host` has it too."""
    lines = listing.splitlines()
    if not any(f"/apps/{app}/" in line for line in lines):
        return False
    hosts = [found[1] for found in (HOST.search(line) for line in lines) if found and found[2] == app]
    return "service" not in hosts or "host" in hosts


def leave_app(sup: SimSupervisor, gone: Callable[[], bool]) -> float:
    """BACK held until the application is gone, as a driver leaves one: at most the 5 s after which
    the manager stops it itself (and closes). Seconds it was held."""
    ctl(sup, "key back down")
    begun = time.monotonic()
    try:
        while time.monotonic() - begun < 6.5 and not gone():
            time.sleep(0.3)
    finally:
        ctl(sup, "key back up")
    return time.monotonic() - begun
