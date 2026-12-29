# SPDX-License-Identifier: MPL-2.0
"""An owner's update: an older NBT Manager with an application, settings and a paired phone gets a new
release from that phone, confirmed on the car. Everything has to be there afterwards, and to work, also
once iDrive has started again."""
from __future__ import annotations

import http.client
import json
import re
import time
import urllib.request

from . import drive
from .manager import REPOSITORY, SUFFIX, installed_version, number_of, release_info, ssh_rc
from .phone import SimPhone, ctl, install_package, wait_for
from .qemu import SimSupervisor

# What the owner has chosen in the manager (its files under manager/), and for the application.
CHOICES = {"theme": "mini\n", "motion": "off\n", "language": "fr\n", "native-audio": "media\n",
           "shortcuts": "{app}\n\n\n", "shortcut-names": "{app}\n\n\n", "app-menu": "list\n{app}\n"}
LANGUAGE = re.compile(r"language (\w+), iDrive \d+, shown (\S+)")
# The manager's own: programs, logs and locks, which an update may change.
OWN = re.compile(r"manager/(debug\.log.*|crash\..*|gui\.lock|nbt-manager-launcher|app-hints)$|/output\.log")


def _number(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def pick(releases: list[dict], target: str, new: str) -> str:
    """The release most owners come from: the newest stable one before `new` for this unit, else the
    newest beta ("" none)."""
    found = []
    for r in releases:
        version = r["tag_name"].removeprefix("v")
        if re.fullmatch(r"\d+\.\d+\.\d+", version) and _number(version) < _number(new) and \
                f"nbt-manager-{version}{SUFFIX[target]}.nbtr" in [a["name"] for a in r["assets"]]:
            found.append((not r["prerelease"], _number(version), version))
    return max(found)[2] if found else ""


def published() -> list[dict]:
    with urllib.request.urlopen(f"https://api.github.com/repos/{REPOSITORY}/releases?per_page=100", timeout=60) as response:
        return json.load(response)


def kept(sup: SimSupervisor) -> dict[str, str]:
    """The owner's files, and what is in them."""
    text = ssh_rc(sup, f"cd {drive.ROOT}; for f in manager/* trust/* trust/*/* data/*/* state/*/installed state/manager/car-id; do "
                       "test -f $f && test $f != manager/nbt-manager-launcher && echo \"@@ $f\" && cat $f && echo; done; true", timeout=60.0)[1]
    files = {}
    for part in text.split("@@ ")[1:]:
        name, _, content = part.partition("\n")
        if not OWN.search(name):
            files[name] = content.rstrip("\n")
    return files


def open_manager(sup: SimSupervisor) -> None:
    """The manager's Apps list; its question to restart, which comes when it has set something up for
    iDrive's next start, answered with Later."""
    drive.open_manager(sup)
    if wait_for(lambda: drive.shown_screen(sup).startswith("restart"), 5.0):
        ctl(sup, "push")
        wait_for(lambda: not drive.shown_screen(sup).startswith("restart"), 5.0)


def settle_in(sup: SimSupervisor, phone: SimPhone, package: str) -> str:
    """The application installed, the owner's choices made, iDrive started again for them; its id."""
    open_manager(sup)
    before = set(phone.apps())
    result = install_package(phone, package, log=lambda text: None, shown=lambda: drive.shown_screen(sup) == "review")
    new = sorted(set(phone.apps()) - before)
    if result[1:2] != ["installed"] or len(new) != 1:
        raise RuntimeError(f"{package}: not installed: {' '.join(result[1:])}")
    app = new[0]
    _, answer = phone.request("POST", "/v1/settings/read", f"{app}\n".encode())
    for line in answer.decode("utf-8", "replace").splitlines():  # every setting that has another value
        name, _, value, values = ([*line.removeprefix("setting=").split("|"), "", "", ""])[:4]
        other = [v for v in values.split(",") if v and v != value]
        if other:
            phone.request("POST", "/v1/settings/set", f"{app}\t{name}\t{other[-1]}\n".encode())
    ctl(sup, "key menu")
    wait_for(lambda: not drive.gui_live(sup), 20.0)
    for name, text in CHOICES.items():
        ssh_rc(sup, f"umask 077; cat > {drive.ROOT}/manager/{name}", stdin_data=text.format(app=app).encode())
    open_manager(sup)  # it sets the shortcut up
    restart(sup)
    return app


def send(sup: SimSupervisor, phone: SimPhone, release: str, patch: str = "") -> None:
    """The release, or the patch that makes it, sent from the phone and confirmed on the car; until the
    new manager is on the screen."""
    version = number_of(int(release_info(release)[1]["sequence"]))
    for left in (2, 1, 0):
        open_manager(sup)
        try:
            result = install_package(phone, patch or release, log=lambda text: None, shown=lambda: drive.shown_screen(sup) == "review")
            break
        except (OSError, http.client.HTTPException) as exc:
            # The old manager's: its menu gives up when its worker checks the package for some seconds
            # (0.43.0 on a busy PC). The owner opens it and sends the release again.
            if not left or drive.gui_live(sup):
                raise
            print(f"  the old manager closed while it took the release ({exc}); sent again", flush=True)
    if result[1:2] != ["installed"]:
        raise RuntimeError(f"NBT Manager {version} was not taken: {' '.join(result[1:])}")
    if not wait_for(lambda: installed_version(sup) == version and drive.gui_live(sup), 60.0):
        raise RuntimeError(f"NBT Manager {version} did not start after the update; the unit has "
                           f"{installed_version(sup) or 'an unfinished one'}")


def wrong(sup: SimSupervisor, phone: SimPhone, app: str, before: dict[str, str], version: str) -> list[str]:
    """What is not as it was."""
    found, now = [], kept(sup)
    for name, content in before.items():
        if name not in now:
            found.append(f"{name} is gone")
        elif now[name] != content:
            found.append(f"{name} has changed: {content[:60]!r} to {now[name][:60]!r}")
    if installed_version(sup) != version:
        found.append(f"the manager is {installed_version(sup) or 'not finished'}, not {version}")
    open_manager(sup)
    said = phone.request("GET", "/v1/manager")[1].decode("utf-8", "replace").split("\t")
    if said[0] != "MANAGER" or not said[2:3] or not said[2].isdigit() or number_of(int(said[2])) != version:
        found.append(f"the phone is not answered by the manager {version}")
    if app not in phone.apps():
        found.append(f"{app} is not listed")
    said = LANGUAGE.findall(drive.manager_log(sup))
    if said[-1:] != [("fr", "fr")]:
        found.append(f"the manager speaks {said[-1:] or 'nothing'}, not French")
    return found


def restart(sup: SimSupervisor) -> None:
    """iDrive started again, which loads the release's own plugin (the EntryNav2: the whole unit)."""
    if drive.gui_live(sup):
        ctl(sup, "key menu")
        wait_for(lambda: not drive.gui_live(sup), 20.0)
    if sup.target.os == "linux":
        standby = drive.restart_unit(sup)
    else:
        idrive = drive.has_idrive(sup)
        drive.stop_screen(sup)
        standby = drive._picture(sup)
        drive.start_screen(sup, idrive, True)
    drive.wait_ready(sup, standby)
    time.sleep(10.0)  # the plugin starts the background services, which hold the manager's lock for a moment


def used(sup: SimSupervisor, app: str) -> list[str]:
    """The application opened with its App shortcut, for some seconds, and left with BACK."""
    drive.open_app(sup, app)
    time.sleep(5.0)
    if not drive.running(sup, app):
        return [f"{app} does not stay open"]
    drive.leave_app(sup, lambda: not drive.running(sup, app))
    return [] if wait_for(lambda: not drive.running(sup, app), 10.0) else [f"{app} does not end with BACK"]
