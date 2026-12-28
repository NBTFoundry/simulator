# SPDX-License-Identifier: MPL-2.0
"""NBT Manager's pages in every language: each page opened once with the controller, then shown in
one after the other as iDrive's language changes. The manager's own tests see that every text has its
characters; whether it has room only shows on the screen: a text that is too long ends in "...".

The pictures stay (<page>-<language>.png), with index.html to look them over: a translation next to
the others of its page."""
from __future__ import annotations

import html
import os
import re
import tempfile
import time
from typing import Callable, Iterator, Optional

from . import drive
from .manager import ssh_rc
from .phone import SimPhone, ctl, install_package, wait_for
from .qemu import SimSupervisor

# iDrive's own number of each language (CurrentLanguage), which its plugin writes for the manager.
NUMBERS = {"en": 2, "fr": 6, "de": 1, "it": 5, "es": 4, "zh": 11, "ja": 13, "cs": 28, "pl": 18, "pt": 17,
           "ru": 14, "ko": 12, "zh-TW": 10}
RECORD = "/dev/shmem/nbt-manager.language"
MENU = f"{drive.ROOT}/manager/app-menu"  # icons or list, and the order of the applications
# Texts known to be cut off in the manager's releases up to 0.56.1 on a screen 1280 points wide: shown
# in the pictures, no reason to fail. One that is mended leaves this list.
CUT = {("app-held", "de"), ("app-held", "ru"), ("reset-order", "ru"), ("restart", "pl"), ("restart", "ru"),
       ("uninstall", "ja")}
END, TOP = ("turn 6",) * 4, ("turn -6",) * 4  # the lists stop at their ends

# (page, the manager's name of its screen, what the driver does to get there from the page before).
# It begins on the application to look at, the first, which has files; the gear wheel is left of it.
WALK: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("apps", "apps", ()),
    ("app-held", "apps", ("push down", "wait 2.3", "push up")),
    ("app-settings", "settings", ("push",)),
    ("app-settings-end", "settings", END),
    ("uninstall", "uninstall", ("push",)),
    ("", "settings", ("key back",)),
    ("app-files", "files", ("turn -1", "push")),
    ("app-usb-files", "usb-files", ("push",)),
    ("", "files", ("key back",)),
    ("", "settings", ("key back",)),
    ("", "apps", ("key back",)),
    ("settings", "settings-sections", ("turn -1", "push")),
    ("settings-end", "settings-sections", END),
    ("reset-order", "settings-sections", ("push",)),
    ("", "settings-sections", ("key back", *TOP)),
    ("display", "settings", ("push",)),
    ("theme", "choice", ("push",)),
    ("", "settings", ("key back", *TOP, "turn 2")),
    ("hud", "choice", ("push",)),
    ("", "settings", ("key back",)),
    ("language", "language", (*END, "push")),
    ("", "settings", ("key back",)),
    ("", "settings-sections", ("key back", *TOP, "turn 1")),
    ("controller", "settings", ("push",)),
    ("", "settings-sections", ("key back", *TOP, "turn 2")),
    ("sound", "settings", ("push",)),
    ("sound-choice", "choice", ("push",)),
    ("", "settings", ("key back",)),
    ("", "settings-sections", ("key back", *TOP, "turn 3")),
    ("pairing", "settings", ("push",)),
    ("pair-method", "pair-method", (*END, "turn -1", "push")),
    ("", "settings", ("key back",)),
    ("phones", "phones", (*END, "push")),
    ("", "settings", ("key back",)),
    ("", "settings-sections", ("key back", *TOP, "turn 4")),
    ("shortcuts", "shortcuts", ("push",)),
    ("shortcut-pick", "shortcut-pick", ("push",)),
    ("", "shortcuts", ("key back",)),
    ("", "settings-sections", ("key back", *TOP, "turn 5")),
    ("maintenance", "settings", ("push",)),
    ("status", "status", ("turn 1", "push")),
    ("gamepad-test", "gamepad-test", ("push",)),
    ("", "status", ("key back",)),
    ("", "settings", ("key back", "turn 1")),
    ("self-test", "self-test", ("push",)),
    ("", "settings", ("key back", "turn 1")),
    ("tools", "tools", ("push",)),
    ("restart", "restart-idrive", ("push",)),
    ("", "tools", ("key back", "turn 1")),
    ("ssh", "ssh-confirm", ("push",)),
    ("", "tools", ("key back",)),
    ("", "settings", ("key back",)),
    ("", "settings-sections", ("key back",)),
    ("", "apps", ("key back",)),
)


def _rows(bmp: bytes) -> Iterator[bytes]:
    """A 32-bit BMP's rows from the top, the brightness (green) of each point."""
    start = int.from_bytes(bmp[10:14], "little")
    width, height = (int.from_bytes(bmp[at:at + 4], "little", signed=True) for at in (18, 22))
    rows = [bmp[start + 4 * width * y + 1:start + 4 * width * (y + 1):4] for y in range(abs(height))]
    return iter(rows if height < 0 else rows[::-1])


# A row through three dots, with nothing after them; the dots' own sizes and distances are compared below.
DOTS = re.compile(rb"(?<!\x01)(\x01{2,8})(\x00{2,8})(\x01{2,8})(\x00{2,8})(\x01{2,8})(?=\x00{8})")
LETTER = 16  # how near the word before the dots is, and how high at least the room above them


def shortened(bmp: bytes) -> list[tuple[int, int]]:
    """Where texts end in "..." for want of room: (x, y) of the dots."""
    rows = list(_rows(bmp))
    found: list[tuple[int, int]] = []
    for level in (90, 160):  # grey texts, white ones on a coloured row
        table = bytes(int(v >= level) for v in range(256))
        lit = [row.translate(table) for row in rows]
        for y, row in enumerate(lit):
            for dots in DOTS.finditer(row):
                a, b = dots.span()
                sizes = [len(dots.group(n)) for n in (1, 3, 5)]
                middles = [dots.start(n) + dots.end(n) for n in (1, 3, 5)]  # twice, to stay whole
                if max(sizes) - min(sizes) > 2 or abs(middles[0] + middles[2] - 2 * middles[1]) > 3:
                    continue
                top, end = y, y + 1  # the rows with something in them, around this one
                while top and any(lit[top - 1][a:b]):
                    top -= 1
                while end < len(lit) and any(lit[end][a:b]):
                    end += 1
                if not max(2, max(sizes) - 3) <= end - top <= max(sizes) + 4:
                    continue
                if any(lit[at][(middles[n] + middles[n + 1]) // 4] for at in range(top, end) for n in (0, 1)):
                    continue  # something joins them: no dots
                around = lit[max(0, top - LETTER):top - 1], lit[end + 1:end + 6]
                if any(any(line[a:b]) for lines in around for line in lines):
                    continue
                if not any(any(line[max(0, a - LETTER):max(0, a - 3)]) for line in lit[max(0, top - LETTER):end]):
                    continue  # no word before them
                if not any(abs(x - a) < 12 and abs(at - top) < 6 for x, at in found):
                    found.append((a, top))
    return found


def _look(sup: SimSupervisor) -> bytes:
    with tempfile.TemporaryDirectory(prefix="nbt-sim-look-") as folder:
        with open(sup.gpu.screenshot(os.path.join(folder, "screen.bmp"))["path"], "rb") as fh:
            return fh.read()


def _settled(sup: SimSupervisor) -> bytes:
    """The picture once it stands (a page with an animation: after 3 s)."""
    end, last = time.monotonic() + 3.0, b""
    while time.monotonic() < end:
        now = _look(sup)
        if now == last:
            break
        last = now
        time.sleep(0.25)
    return last


def _speak(sup: SimSupervisor, number: int) -> None:
    ssh_rc(sup, f"umask 077; cat > {RECORD}", stdin_data=f"NBTLANG1\nvalue={number}\n".encode())


def _go(sup: SimSupervisor, page: str, screen: str, steps: tuple[str, ...]) -> None:
    before, was = drive.log_end(sup), drive.shown_screen(sup)
    for step in steps:
        if step.startswith("wait"):
            time.sleep(float(step.split()[1]))
            continue
        ctl(sup, step)
        time.sleep(0.4)

    def there() -> bool:
        return drive.shown_screen(sup) == screen and (was == screen or drive.log_since(sup, before) != "")
    if not wait_for(there, 8.0, 0.3):
        raise RuntimeError(f"{page or 'back'}: the manager shows {drive.shown_screen(sup) or 'nothing'}, not {screen}")
    time.sleep(0.6)


SHOWN = re.compile(r"iDrive (?:language )?\d+[;,] shown (\S+)")  # as it changes; as the manager opens


def _in_each(sup: SimSupervisor, page: str, out: str, wrong: list[str]) -> None:
    """The page on the screen in every language."""
    missing = []
    for code, number in [*NUMBERS.items()][::-1]:  # English last, for the next page
        said = drive.log_end(sup)
        _speak(sup, number)
        if not wait_for(lambda: SHOWN.findall(drive.log_since(sup, said))[-1:] == [code], 5.0, 0.2):
            missing.append(code)
        now = _settled(sup)
        sup.gpu.screenshot(os.path.join(out, f"{page}-{code}.png"))
        cut = shortened(now)
        if cut and (page, code) not in CUT:
            wrong.append(f"{page} in {code}: {len(cut)} text(s) cut off, at " + " ".join(f"{x},{y}" for x, y in cut))
    if missing:
        wrong.append(f"{page}: not shown in {' '.join(missing)}")


# From iDrive's main menu to its list of languages: for each page the row to press, from the top
# (LAST: from the end). The list begins with English, then German.
LAST = -1
TO_LANGUAGE = {"evo": (3, 1, 1), "entrynav2": (3, 1, 1), "nbt": (LAST, 2, 0)}
ROWS = {"en": 0, "de": 1}


def _choose(sup: SimSupervisor, code: str) -> str:
    """iDrive's language changed in its own settings; "" when its plugin told the manager, else where
    iDrive went. A turn that was lost on a busy PC chose another one: again then, as the driver would."""
    went = []
    for _ in range(3):
        way: list[str] = []
        if _press_language(sup, code, way):
            return ""
        went.append(" ".join(way))
    return "; ".join(went)


def _press_language(sup: SimSupervisor, code: str, way: list[str]) -> bool:
    """`way`: where iDrive was at each press, (state, focus, row)."""
    drive.main_menu(sup)
    main = drive.MAIN_MENU.get(sup.target.id)
    for row in (*TO_LANGUAGE[sup.target.id], ROWS[code]):
        page = drive.context(sup)
        for _ in range(3):
            ctl(sup, "turn 8" if row == LAST else "turn -8")
            time.sleep(1.0)
            if row > 0:
                ctl(sup, f"turn {row}")
                time.sleep(1.0)
            now = drive.context(sup)
            if not now or row == LAST or now[0] == main or now[2] == row + 1:  # the EntryNav2's does not say
                break
        way.append("/".join(map(str, drive.context(sup) or ("?",))))
        ctl(sup, "push")
        time.sleep(2.0)
        if page and page[0] == drive.state(sup) == main:
            ctl(sup, "push")  # the first one only left the main menu's overview
            time.sleep(2.0)
        if page and len(way) <= len(TO_LANGUAGE[sup.target.id]):
            # The next page may take longer on a busy PC: turned before it is there, the knob moves this one.
            wait_for(lambda: drive.state(sup) != page[0], 8.0, 0.5)
    return wait_for(lambda: _told(sup) == NUMBERS[code], 10.0, 0.5)


def _told(sup: SimSupervisor) -> int:
    found = re.search(r"value=(\d+)", ssh_rc(sup, f"cat {RECORD} 2>/dev/null")[1])
    return int(found.group(1)) if found else 0


def follows(sup: SimSupervisor) -> str:
    """The manager speaks the language that is chosen in iDrive's settings: German, then English again.
    What is wrong, or ""."""
    if drive.gui_live(sup):
        ctl(sup, "key menu")
        wait_for(lambda: not drive.gui_live(sup), 10.0)
    if _told(sup) != NUMBERS["en"]:
        return f"iDrive should speak English, the manager was told {_told(sup) or 'nothing'}"
    said = drive.log_end(sup)
    went = _choose(sup, "de")
    if went:
        return f"iDrive's settings were changed to German, the manager was told {_told(sup) or 'nothing'} (iDrive: {went})"
    drive.open_manager(sup)
    spoken = wait_for(lambda: SHOWN.findall(drive.log_since(sup, said))[-1:] == ["de"], 5.0)
    ctl(sup, "key menu")
    wait_for(lambda: not drive.gui_live(sup), 10.0)
    went = _choose(sup, "en")
    if went:
        return f"iDrive's settings were changed back to English, the manager was told {_told(sup) or 'nothing'} (iDrive: {went})"
    return "" if spoken else "the manager does not speak German, which it was told"


def _index(out: str, pages: list[str], wrong: list[str]) -> None:
    with open(os.path.join(out, "index.html"), "w", encoding="utf-8") as fh:
        fh.write("<!doctype html><meta charset=utf-8><title>NBT Manager's pages in every language</title>"
                 "<style>body{font:15px sans-serif;background:#222;color:#eee}figure{display:inline-block;margin:6px}"
                 "img{width:700px}</style>" + "".join(f"<p>{html.escape(w)}</p>" for w in wrong))
        for page in pages:
            fh.write(f"<h2>{page}</h2>" + "".join(
                f"<figure><img loading=lazy src='{page}-{code}.png'><figcaption>{code}</figcaption></figure>" for code in NUMBERS))


def check(sup: SimSupervisor, phone: Optional[SimPhone], app: str, package: str, out: str,
          only: Optional[list[str]] = None, say: Callable[[str], None] = lambda _text: None) -> list[str]:
    """Every page; what is wrong. `app`: an installed one that takes files, `package`: one to send
    from the phone for the pages of an installation ("" none)."""
    os.makedirs(out, exist_ok=True)
    kept = {path: ssh_rc(sup, f"cat {path} 2>/dev/null") for path in (RECORD, MENU)}
    wrong: list[str] = []
    pages: list[str] = []

    def each(page: str) -> None:
        if page and (not only or page in only):
            say(page)
            _in_each(sup, page, out, wrong)
            pages.append(page)

    _speak(sup, NUMBERS["en"])
    if drive.gui_live(sup):  # it opens with the cursor on the first application, which is to be `app`
        ctl(sup, "key menu")
        wait_for(lambda: not drive.gui_live(sup), 10.0)
        time.sleep(1.0)
    ssh_rc(sup, f"umask 077; cat > {MENU}", stdin_data=f"icons\n{app}\n".encode())
    drive.open_manager(sup)
    time.sleep(1.0)
    try:
        for page, screen, steps in WALK:
            _go(sup, page, screen, steps)
            each(page)
        if package:
            install_package(phone, package, log=say, shown=lambda: _reviewed(sup, each))
            if drive.shown_screen(sup) == "result":
                ctl(sup, "turn -1")  # which keeps it from closing by itself
                ctl(sup, "turn 1")
                each("result")
            ctl(sup, "push")
    finally:
        for path, (rc, text, _) in kept.items():
            ssh_rc(sup, f"umask 077; cat > {path}" if rc == 0 else f"rm -f {path}", stdin_data=text.encode())
        _index(out, pages, wrong)
    return wrong


def _reviewed(sup: SimSupervisor, each: Callable[[str], None]) -> bool:
    if drive.shown_screen(sup) != "review":
        return False
    time.sleep(1.0)
    each("review")
    return True
