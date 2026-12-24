# SPDX-License-Identifier: MPL-2.0
"""A person at the window: an X display of the test's own (Xvfb), keys and mouse as the X server
passes them on (XTest), the picture as the window shows it."""
from __future__ import annotations

import ctypes
import os
import subprocess
import time
from ctypes import POINTER, Structure, byref, c_char_p, c_int, c_long, c_uint, c_ulong, c_void_p

KEYS = {"Shift": 0xFFE1, "Up": 0xFF52, "Down": 0xFF54, "Left": 0xFF51, "Right": 0xFF53, "Enter": 0xFF0D, "Space": 0x20,
        "Backspace": 0xFF08, "Esc": 0xFF1B, "Home": 0xFF50, "Ctrl": 0xFFE3, "m": 0x6D, "o": 0x6F}


class _Image(Structure):
    _fields_ = [("width", c_int), ("height", c_int), ("xoffset", c_int), ("format", c_int), ("data", POINTER(ctypes.c_char)),
                ("byte_order", c_int), ("bitmap_unit", c_int), ("bitmap_bit_order", c_int), ("bitmap_pad", c_int),
                ("depth", c_int), ("bytes_per_line", c_int), ("bits_per_pixel", c_int)]


class _ClientMessage(Structure):
    _fields_ = [("type", c_int), ("serial", c_ulong), ("send_event", c_int), ("display", c_void_p), ("window", c_ulong),
                ("message_type", c_ulong), ("format", c_int), ("data", c_long * 5), ("pad", c_long * 24)]


class Desktop:
    """An empty desktop without a window manager. `title`: a word of the title of the window at which
    the person sits."""

    def __init__(self, title: str = "simulator", size: str = "1600x700") -> None:
        self.wanted = title
        read_end, write_end = os.pipe()
        self.server = subprocess.Popen(["Xvfb", "-displayfd", str(write_end), "-screen", "0", f"{size}x24", "-nolisten",
                                        "tcp"], pass_fds=[write_end], stderr=subprocess.DEVNULL)
        os.close(write_end)
        self.name = ":" + os.read(read_end, 16).decode().strip()
        os.close(read_end)
        x, self.xtst = ctypes.CDLL("libX11.so.6"), ctypes.CDLL("libXtst.so.6")
        x.XOpenDisplay.restype, x.XOpenDisplay.argtypes = c_void_p, [c_char_p]
        x.XDefaultRootWindow.restype, x.XDefaultRootWindow.argtypes = c_ulong, [c_void_p]
        x.XInternAtom.restype, x.XInternAtom.argtypes = c_ulong, [c_void_p, c_char_p, c_int]
        x.XGetImage.restype = POINTER(_Image)
        x.XGetImage.argtypes = [c_void_p, c_ulong, c_int, c_int, c_uint, c_uint, c_ulong, c_int]
        x.XKeysymToKeycode.argtypes = [c_void_p, c_ulong]
        x.XkbKeycodeToKeysym.restype, x.XkbKeycodeToKeysym.argtypes = c_ulong, [c_void_p, c_uint, c_int, c_int]
        x.XQueryTree.argtypes = [c_void_p, c_ulong, POINTER(c_ulong), POINTER(c_ulong), POINTER(POINTER(c_ulong)), POINTER(c_uint)]
        x.XFetchName.argtypes = [c_void_p, c_ulong, POINTER(c_char_p)]
        x.XSetInputFocus.argtypes = [c_void_p, c_ulong, c_int, c_ulong]
        x.XSendEvent.argtypes = [c_void_p, c_ulong, c_int, c_long, c_void_p]
        x.XSync.argtypes = [c_void_p, c_int]
        x.XGetGeometry.argtypes = [c_void_p, c_ulong, POINTER(c_ulong), POINTER(c_int), POINTER(c_int)] + [POINTER(c_uint)] * 4
        x.XDestroyImage = None  # a macro: the image is freed by hand
        x.XFree.argtypes = [c_void_p]
        x.XDisplayWidth.argtypes = x.XDisplayHeight.argtypes = [c_void_p, c_int]
        x.XMoveWindow.argtypes = [c_void_p, c_ulong, c_int, c_int]
        x.XResizeWindow.argtypes = [c_void_p, c_ulong, c_uint, c_uint]
        for name in ("XTestFakeKeyEvent", "XTestFakeButtonEvent"):
            getattr(self.xtst, name).argtypes = [c_void_p, c_uint, c_int, c_ulong]
        self.xtst.XTestFakeMotionEvent.argtypes = [c_void_p, c_int, c_int, c_int, c_ulong]
        self.x = x
        self.display = x.XOpenDisplay(self.name.encode())
        assert self.display, f"no display {self.name}"
        self.root = x.XDefaultRootWindow(self.display)

    def windows(self) -> list[tuple[int, str]]:
        """(window, title) of each program's."""
        root, parent, count = c_ulong(), c_ulong(), c_uint()
        children = POINTER(c_ulong)()
        self.x.XQueryTree(self.display, self.root, byref(root), byref(parent), byref(children), byref(count))
        found = []
        for i in range(count.value):
            title = c_char_p()
            if self.x.XFetchName(self.display, children[i], byref(title)) and title.value:
                found.append((int(children[i]), title.value.decode("utf-8", "replace")))
                self.x.XFree(title)
        if children:
            self.x.XFree(children)
        return found

    def window(self) -> int:
        """The program's, with the keyboard on it, as a click on it gives."""
        found = [window for window, title in self.windows() if self.wanted in title]
        assert len(found) == 1, f"the window ({self.wanted}) is there once: {self.windows()}"
        self.x.XMoveWindow(self.display, found[0], 0, 0)  # without a window manager it may be half outside
        self.x.XSetInputFocus(self.display, found[0], 1, 0)
        self.x.XSync(self.display, 0)
        return found[0]

    def title(self) -> str:
        return next((title for _, title in self.windows() if self.wanted in title), "")

    def key(self, name: str, down: bool) -> None:
        code = self.x.XKeysymToKeycode(self.display, KEYS.get(name) or ord(name)) & 0xFF
        self.xtst.XTestFakeKeyEvent(self.display, code, down, 0)
        self.x.XSync(self.display, 0)

    def type(self, keys: str, held: float = 0.05) -> None:
        """"Up", or "Shift+Up"."""
        names = keys.split("+")
        for name in names:
            self.key(name, True)
        time.sleep(held)
        for name in reversed(names):
            self.key(name, False)

    def write(self, text: str) -> None:
        """What a US keyboard has."""
        for char in text:
            code = self.x.XKeysymToKeycode(self.display, ord(char)) & 0xFF
            plain = self.x.XkbKeycodeToKeysym(self.display, code, 0, 0) == ord(char)
            self.type(char if plain else f"Shift+{char}", 0.01)

    def resize(self, width: int, height: int) -> None:
        self.x.XResizeWindow(self.display, self.window(), width, height)
        self.x.XSync(self.display, 0)

    def button(self, number: int, held: float = 0.05, at: tuple[int, int] = (-1, -1)) -> None:
        """1 left, 3 right, 4 and 5 the wheel, in the middle of the window or `at` a point of it."""
        _, x, y, width, height = self._geometry()
        across, down = at if at != (-1, -1) else (width // 2, height // 2)
        self.xtst.XTestFakeMotionEvent(self.display, -1, x + across, y + down, 0)
        self.x.XSync(self.display, 0)
        self.xtst.XTestFakeButtonEvent(self.display, number, True, 0)
        self.x.XSync(self.display, 0)
        time.sleep(held)
        self.xtst.XTestFakeButtonEvent(self.display, number, False, 0)
        self.x.XSync(self.display, 0)

    def _geometry(self) -> tuple[int, int, int, int, int]:
        window, root, x, y = self.window(), c_ulong(), c_int(), c_int()
        width, height, border, depth = c_uint(), c_uint(), c_uint(), c_uint()
        self.x.XGetGeometry(self.display, window, byref(root), byref(x), byref(y), byref(width), byref(height), byref(border),
                            byref(depth))
        return window, x.value, y.value, width.value, height.value

    def picture(self) -> list[bytes]:
        """What the window shows: its rows from the top, red, green and blue of each point."""
        _, x, y, width, height = self._geometry()
        desktop = [int(size(self.display, 0)) for size in (self.x.XDisplayWidth, self.x.XDisplayHeight)]
        assert 0 <= x <= desktop[0] - width and 0 <= y <= desktop[1] - height, \
            f"the window is not all on the desktop ({desktop}): {width}x{height} at {x},{y}"
        # From the desktop, where it is the only one: a window not shown yet has no picture to take.
        image = self.x.XGetImage(self.display, self.root, x, y, width, height, 0xFFFFFFFF, 2)
        assert image and image.contents.bits_per_pixel == 32
        line = image.contents.bytes_per_line
        raw = ctypes.string_at(image.contents.data, line * height)
        rows = []
        for y in range(height):
            row, out = raw[y * line:y * line + 4 * width], bytearray(3 * width)
            out[0::3], out[1::3], out[2::3] = row[2::4], row[1::4], row[0::4]
            rows.append(bytes(out))
        self.x.XFree(image.contents.data)
        self.x.XFree(image)
        return rows

    def close_window(self) -> None:
        """The cross in the window's title bar."""
        window, event = self.window(), _ClientMessage()
        event.type, event.window, event.format = 33, window, 32  # ClientMessage
        event.message_type = self.x.XInternAtom(self.display, b"WM_PROTOCOLS", 0)
        event.data[0] = self.x.XInternAtom(self.display, b"WM_DELETE_WINDOW", 0)
        self.x.XSendEvent(self.display, window, 0, 0, byref(event))
        self.x.XSync(self.display, 0)

    def end(self) -> None:
        self.server.terminate()
        self.server.wait()
