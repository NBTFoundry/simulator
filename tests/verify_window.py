#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The window alone, without a unit: every key and button README names, held keys, a covered
window, its cross, and what is said when no window can be opened. On a display of its own (Xvfb),
a few seconds; needs `make host` only, no firmware.

    tests/verify_window.py"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time

from simtest import check, wait_until
from xwindow import Desktop

from nbtsim.gpu import GpuDaemon

# README's table: what is pressed, and what the controller then does.
KEYS = {
    "Up": ["turn -1"], "Down": ["turn 1"], "Enter": ["push down", "push up"], "Space": ["push down", "push up"],
    "Left": ["tilt left"], "Right": ["tilt right"], "Shift+Up": ["tilt up"], "Shift+Down": ["tilt down"],
    "Backspace": ["key back down", "key back up"], "Esc": ["key back down", "key back up"],
    "Home": ["key menu down", "key menu up"], "m": ["key menu down", "key menu up"],
    "o": ["key option down", "key option up"],
}
BUTTONS = {1: ["push down", "push up"], 3: ["key back down", "key back up"], 4: ["turn -1"], 5: ["turn 1"]}


def main() -> int:
    desktop = Desktop()
    os.environ.update(DISPLAY=desktop.name, SDL_VIDEODRIVER="x11", SDL_AUDIODRIVER="dummy")
    os.environ.pop("WAYLAND_DISPLAY", None)
    with tempfile.TemporaryDirectory(prefix="nbt-sim-window-") as folder:
        shared = os.path.join(folder, "shm")
        with open(shared, "wb") as fh:
            fh.truncate(32 << 20)
        gpu = GpuDaemon(shared, os.path.join(folder, "gpu.sock"), os.path.join(folder, "gpu.log"), headless=False,
                        title="simulator - test")
        try:
            check(not gpu.start()["headless"], "the window opens")
            assert gpu.proc is not None
            check(len(desktop.picture()) == 540 and len(desktop.picture()[0]) == 3 * 1440, "at the panel's size")

            def pressed(act, wanted: int) -> list[str]:
                got: list[str] = []
                gpu.events()
                act()
                wait_until(lambda: got.extend(gpu.events()) or len(got) >= wanted, 1.0, 0.01)
                time.sleep(0.02)
                return got + gpu.events()

            for keys, wanted in KEYS.items():
                got = pressed(lambda: desktop.type(keys), len(wanted))
                check(got == wanted, f"{keys}: {got}")
            for number, wanted in BUTTONS.items():
                got = pressed(lambda: desktop.button(number), len(wanted))
                check(got == wanted, f"mouse button {number}: {got}")

            desktop.window()
            desktop.key("Ctrl", True)
            got = pressed(lambda: desktop.button(1, at=(360, 135)), 2)
            desktop.key("Ctrl", False)
            check(got == ["touch down 360 135", "touch up 360 135"], f"Ctrl and a click are a finger: {got}")

            gpu.events()
            desktop.window()
            for key in ("Down", "Backspace", "Left", "Enter"):  # longer than the server's delay before it repeats
                desktop.key(key, True)
                time.sleep(1.0)
                got = gpu.events()
                desktop.key(key, False)
                time.sleep(0.05)
                got += ["-"] + gpu.events()
                if key == "Down":
                    check(got.count("turn 1") > 5, f"Down kept pressed goes on turning ({got.count('turn 1')} steps)")
                else:
                    wanted = {"Backspace": ["key back down", "-", "key back up"], "Left": ["tilt left", "-"],
                              "Enter": ["push down", "-", "push up"]}[key]
                    check(got == wanted, f"{key} kept pressed: {got}")

            desktop.window()
            desktop.key("Backspace", True)
            time.sleep(0.1)
            gpu.events()
            desktop.x.XSetInputFocus(desktop.display, desktop.root, 1, 0)  # another program is clicked
            desktop.x.XSync(desktop.display, 0)
            check(wait_until(lambda: "key back up" in gpu.events(), 2.0), "the key is let go when the window loses the keyboard")
            desktop.key("Backspace", False)

            desktop.window()
            gpu.events()
            for number in range(80):  # more than the queue holds while nobody reads it
                if number == 50:
                    desktop.key("Esc", True)
                desktop.type("Down", held=0.0)
            desktop.key("Esc", False)
            time.sleep(0.1)
            got = []
            while more := gpu.events():
                got += more
            check(got.count("key back down") == got.count("key back up") == 1, f"a full queue leaves no key pressed ({len(got)} events)")

            gpu.set_title('simulator - "app": installed')
            check(wait_until(lambda: "installed" in desktop.title(), 2.0), f"its title: {desktop.title()}")
            desktop.close_window()
            check(gpu.proc.wait(5) == 0, "its cross ends it")
        finally:
            gpu.stop()
            desktop.end()

        os.environ["DISPLAY"] = ":4711"
        refused = GpuDaemon(shared, os.path.join(folder, "gpu.sock"), os.path.join(folder, "gpu.log"), headless=False)
        try:
            refused.start()
        except RuntimeError as exc:
            check("no window" in str(exc), f"a desktop that is not there is said: {exc}")
        else:
            refused.stop()
            check(False, "a desktop that is not there is said")
    print("\nTHE WINDOW PASSED", flush=True)
    return 0


if __name__ == "__main__":
    if subprocess.run(["which", "Xvfb"], stdout=subprocess.DEVNULL).returncode:
        raise SystemExit("verify_window: Xvfb is missing (Debian: apt install xvfb libxtst6)")
    sys.exit(main())
