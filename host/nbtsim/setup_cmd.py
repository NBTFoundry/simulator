# SPDX-License-Identifier: MPL-2.0
"""`nbt-sim setup` (or ./setup.sh): everything between a fresh checkout and a running unit.

  ./setup.sh                                 asks for the folders it does not know
  ./setup.sh --qnx DIR --firmware DIR        NBT EVO
  ./setup.sh --qnx DIR --nbt DIR             NBT
  ./setup.sh --check                         only says what is missing

It checks the PC's packages and prints the command that installs the missing ones, gets the
submodules, builds the window and the units' images, downloads the newest NBT Manager and adds
the simulators to the desktop's application menu. It never asks for root and changes nothing
outside this folder, ~/.cache/nbt-sim*, ~/.config/nbt-sim and the menu entries.

Run it again after an update of this repository: images are kept, what runs in them is built anew.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from typing import Optional

from . import manager, paths
from .init_cmd import run_init
from .targets import get_target

UNITS = {"evo": "NBT EVO", "nbt": "NBT"}
SUBMODULES = {"": ["third_party/sdk"], "evo": ["third_party/u-boot", "third_party/bsp-qnx65-qemu-virt-a15"]}
# What the shared parts and NBT EVO's U-Boot need: (what is looked for, Debian/Ubuntu, Fedora, Arch).
# A name is a program (or one of several, "|"), "pc:" a pkg-config module,
# "lib32:" a 32-bit library, "/" a file.
PACKAGES = {
    "": (
        ("git", "git", "git", "git"),
        ("make", "make", "make", "make"),
        ("cc", "gcc", "gcc", "gcc"),
        ("pkg-config", "pkg-config", "pkgconf-pkg-config", "pkgconf"),
        ("openssl", "openssl", "openssl", "openssl"),
        ("ssh", "openssh-client", "openssh-clients", "openssh"),
        ("sfdisk", "fdisk", "util-linux", "util-linux"),
        ("cmp", "diffutils", "diffutils", "diffutils"),
        ("qemu-img", "qemu-utils", "qemu-img", "qemu-img"),
        ("pc:egl", "libegl-dev", "mesa-libEGL-devel", "libglvnd"),
        ("pc:glesv2", "libgles-dev", "mesa-libGLES-devel", "libglvnd"),
        ("pc:sdl2", "libsdl2-dev", "SDL2-devel", "sdl2-compat"),
        ("pc:zlib", "zlib1g-dev", "zlib-devel", "zlib"),
        # The QNX compiler is a set of 32-bit programs.
        ("/lib/ld-linux.so.2", "libc6-i386", "glibc.i686", "lib32-glibc"),
        ("lib32:libz.so.1", "lib32z1", "zlib-ng-compat.i686", "lib32-zlib"),
    ),
    "evo": (
        ("qemu-system-arm", "qemu-system-arm", "qemu-system-arm", "qemu-system-arm"),
        ("arm-linux-gnueabihf-gcc|arm-linux-gnu-gcc|arm-none-eabi-gcc", "gcc-arm-linux-gnueabihf", "gcc-arm-linux-gnu",
         "arm-none-eabi-gcc"),
        ("bison", "bison", "bison", "bison"),
        ("flex", "flex", "flex", "flex"),
        ("bc", "bc", "bc", "bc"),
        ("patch", "patch", "patch", "patch"),
    ),
    "nbt": (
        ("qemu-system-i386", "qemu-system-x86", "qemu-system-x86", "qemu-system-x86"),
    ),
}
INSTALL = (
    ("apt-get", 1, "sudo apt install"),
    ("dnf", 2, "sudo dnf install"),
    ("pacman", 3, "sudo pacman -S --needed"),
)


class SetupError(Exception):
    """Something the person has to put right; the text says what."""


def say(text: str) -> None:
    print(f"\n== {text}", flush=True)


def is_32_bit(library: str) -> bool:
    try:
        with open(library, "rb") as fh:
            return fh.read(5) == b"\x7fELF\x01"
    except OSError:
        return False


def there(what: str) -> bool:
    if "|" in what:
        return any(there(one) for one in what.split("|"))
    if what.startswith("pc:"):
        return shutil.which("pkg-config") is not None and subprocess.run(
            ["pkg-config", "--exists", what[3:]], stderr=subprocess.DEVNULL).returncode == 0
    if what.startswith("lib32:"):
        folders = ("/lib32", "/usr/lib32", "/usr/lib/i386-linux-gnu", "/lib/i386-linux-gnu", "/usr/lib")
        return any(is_32_bit(os.path.join(folder, what[6:])) for folder in folders)
    if what.startswith("/"):
        return os.path.exists(what)
    # Debian keeps sfdisk out of a user's PATH.
    return shutil.which(what, path=os.environ.get("PATH", "") + ":/usr/sbin:/sbin") is not None


def missing_packages(units: list[str]) -> list[tuple[str, ...]]:
    return [row for part in ("", *units) for row in PACKAGES[part] if not there(row[0])]


def install_line(rows: list[tuple[str, ...]]) -> str:
    for tool, column, command in INSTALL:
        if shutil.which(tool):
            return f"{command} {' '.join(dict.fromkeys(row[column] for row in rows))}"
    return "install (Debian's names): " + " ".join(dict.fromkeys(row[1] for row in rows))


def qnx_folder(given: str) -> str:
    """The toolchain's folder with an env.sh. A plain QNX SDP installation (host/, target/) has
    none: one is written in the simulator's settings folder."""
    folder = os.path.abspath(os.path.expanduser(given))
    if os.path.isfile(os.path.join(folder, "env.sh")):
        return folder
    host, target = os.path.join(folder, "host/linux/x86"), os.path.join(folder, "target/qnx6")
    if not os.path.isfile(os.path.join(host, "usr/bin/qcc")) or not os.path.isdir(target):
        raise SetupError(f"{folder}: no QNX 6.5 toolchain (neither env.sh nor host/linux/x86/usr/bin/qcc)")
    lines = [f'export QNX_HOST="{host}"', f'export QNX_TARGET="{target}"', 'export PATH="$QNX_HOST/usr/bin:$PATH"']
    if os.path.isdir(os.path.join(folder, "config")):
        lines.append(f'export QNX_CONFIGURATION="{os.path.join(folder, "config")}"')
    out = os.path.join(paths.CONFIG_DIR, "qnx")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "env.sh"), "w", encoding="utf-8") as fh:
        fh.write("# Written by nbt-sim setup.\n" + "\n".join(lines) + "\n")
    return out


def check_compiler(qnx: str, units: list[str]) -> None:
    res = subprocess.run(["bash", "-c", f'. "{qnx}/env.sh" && command -v mkifs >/dev/null && qcc -V'],
                         capture_output=True, text=True)
    for unit in units:
        variant = get_target(unit).qnx_variant
        if variant not in res.stdout + res.stderr:
            raise SetupError(f"{qnx}: its qcc does not build for {UNITS[unit]} ({variant}): "
                             f"{(res.stderr or res.stdout).strip()[:200] or 'no mkifs or qcc'}")
        with tempfile.TemporaryDirectory(prefix="nbt-sim-setup-") as work:
            with open(os.path.join(work, "a.c"), "w", encoding="utf-8") as fh:
                fh.write("#include <stdio.h>\nint main(void) { return puts(\"\") < 0; }\n")
            built = subprocess.run(["bash", "-c", f'. "{qnx}/env.sh" && cd "{work}" && qcc -V{variant} -o a a.c'],
                                   capture_output=True, text=True)
        if built.returncode:
            raise SetupError(f"{qnx}: it does not build a program for {UNITS[unit]}:\n{built.stderr.strip()[:600]}")


def firmware_folder(given: str) -> str:
    folder = os.path.abspath(os.path.expanduser(given))
    for name in ("opt/hmi/ID5/bin/HmiMain3D", "opt/sys", "etc/someip/someip.conf"):
        if not os.path.exists(os.path.join(folder, name)):
            raise SetupError(f"{folder}: no {name}. It takes a folder with a copy of an NBT EVO's /opt and /etc")
    return folder


def nbt_folder(given: str) -> str:
    """NBT's /opt files: such a folder, or BMW's flash data (PSdZData) to take them from."""
    folder = os.path.abspath(os.path.expanduser(given))
    if os.path.isfile(os.path.join(folder, "sys/bin/servicebroker")):
        return folder
    for swe in (os.path.join(folder, "swe"), folder):
        if os.path.isdir(os.path.join(swe, "btld")) and os.path.isdir(os.path.join(swe, "swfl")):
            out = os.path.join(paths.CACHE_ROOT, "nbt-opt")
            if subprocess.run([sys.executable, os.path.join(paths.ROOT, "tools/nbt_unit_opt.py"), swe, out]).returncode:
                raise SetupError(f"{swe}: NBT's files could not be taken from it")
            return out
    raise SetupError(f"{folder}: neither NBT's /opt (sys/bin/servicebroker) nor a PSdZData folder (swe/btld, swe/swfl)")


def ask(question: str) -> Optional[str]:
    if not sys.stdin.isatty():
        return None
    return input(f"{question}: ").strip() or None


def folders(args: argparse.Namespace) -> tuple[dict[str, str], list[str]]:
    """The input folders (given, kept, or asked for) and the units they allow."""
    kept = paths.settings()
    qnx = args.qnx or kept.get("qnx")
    if not qnx and os.path.exists(os.path.join(paths.DEFAULTS["qnx"], "env.sh")):
        qnx = paths.DEFAULTS["qnx"]
    qnx = qnx or ask("Folder of the QNX 6.5 SP1 toolchain")
    if not qnx:
        raise SetupError("--qnx DIR is needed: the QNX 6.5 SP1 toolchain")
    found = {"qnx": qnx_folder(qnx)}
    firmware, nbt = args.firmware or kept.get("firmware"), args.nbt or kept.get("nbt")
    if not firmware and not nbt:
        firmware = ask("Folder with an NBT EVO's opt and etc (empty: no NBT EVO)")
        nbt = ask("Folder of BMW's flash data, PSdZData, for NBT's controller (empty: no controller)")
    if firmware:
        found["firmware"] = firmware_folder(firmware)
    if nbt:
        found["nbt"] = nbt_folder(nbt)
    units = [u for u in args.units.split(",") if u] if args.units else (["evo"] if firmware else []) + ["nbt"]
    for unit in units:
        if unit not in UNITS:
            raise SetupError(f"--units: {unit}? It takes evo, nbt or evo,nbt")
    if "evo" in units and not firmware:
        raise SetupError("--firmware DIR is needed for NBT EVO: a folder with a copy of the unit's /opt and /etc")
    return found, units


def submodules(units: list[str]) -> None:
    """Fetched as .gitmodules says (SSH), or over HTTPS for who has no SSH key at GitHub."""
    wanted = [p for part in ("", *units) for p in SUBMODULES.get(part, [])]
    steps = [(paths.ROOT, wanted), (os.path.join(paths.ROOT, "third_party/sdk"), ["third_party/OpenGL-Registry"])]
    env = dict(os.environ, GIT_SSH_COMMAND=os.environ.get("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=15"))
    https = ["-c", "url.https://github.com/.insteadOf=git@github.com:"]
    ssh = subprocess.run(["bash", "-c", f"{env['GIT_SSH_COMMAND']} -T git@github.com"], capture_output=True,
                         text=True, env=env, stdin=subprocess.DEVNULL)
    prefix = [] if "successfully authenticated" in ssh.stderr else https
    for folder, names in steps:
        if subprocess.run(["git", "-C", folder, *prefix, "submodule", "update", "--init", "--depth", "1", *names],
                          env=env).returncode:
            raise SetupError(f"the submodules of {folder} could not be fetched")


def cmd_setup(args: argparse.Namespace) -> int:
    try:
        return run(args)
    except (SetupError, RuntimeError, subprocess.CalledProcessError, OSError) as exc:
        print(f"\nsetup: {exc}", file=sys.stderr)
        return 1


def run(args: argparse.Namespace) -> int:
    found, units = folders(args)
    say("Units: " + ", ".join(UNITS[u] for u in units))
    for name, folder in found.items():
        print(f"{name:9} {folder}")
    if "nbt" in units and "nbt" not in found:
        print("NBT has no controller without --nbt: the manager is shown, its keys do nothing")
    missing = missing_packages(units)
    if missing:
        raise SetupError("missing on this PC: " + ", ".join(row[0].split("|")[0].removeprefix("pc:") for row in missing) +
                         f"\n\n  {install_line(missing)}\n\n" +
                         ("(lib32-*: with the multilib repository on in /etc/pacman.conf)\n" if shutil.which("pacman") else "") +
                         "Then run this again.")
    check_compiler(found["qnx"], units)
    if "nbt" in units and not os.access("/dev/kvm", os.R_OK | os.W_OK):
        print("NBT will be slow: this account may not use /dev/kvm (sudo usermod -aG kvm $USER, then log in again)")
    print("This PC has what it takes")
    if args.check:
        return 0
    paths.save_settings(found)

    say("Submodules")
    submodules(units)
    say("The window")
    subprocess.run(["make", "-C", paths.ROOT, f"QNX65_TOOLS={found['qnx']}", "host"], check=True,
                   stdout=subprocess.DEVNULL)
    for unit in units:
        root = paths.FULL_CACHE_ROOT if unit == "evo" else paths.CACHE_ROOT
        kept = os.path.exists(os.path.join(root, unit, "base.qcow2")) and not args.rebuild
        say(f"{UNITS[unit]}: " + ("what runs in it (its disk is kept; --rebuild makes it anew)" if kept
                                  else "its image, a few minutes" if unit == "evo" else "its image"))
        run_init(get_target(unit), cache_root=root, rebuild_qcow2=not kept, quiet=True)
    if not args.no_manager:
        say("NBT Manager")
        version = manager.newest_version()
        for unit in units:
            print(manager.fetch_release(version, x86=unit == "nbt"))
    if not args.no_menu:
        say("The application menu")
        from .app import cmd_install_desktop
        cmd_install_desktop(args)
    say("Ready")
    for unit in units:
        print(f'"{UNITS[unit]} simulator" in the application menu, or: ./bin/nbt-sim app --target {unit}')
    return 0


def add_parser(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser("setup", help="Set up or update the simulator (./setup.sh)", description=__doc__,
                       formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--qnx", metavar="DIR", help="the QNX 6.5 SP1 toolchain (kept for the next time, as the others)")
    p.add_argument("--firmware", metavar="DIR", help="for NBT EVO: a folder with a copy of the unit's opt and etc")
    p.add_argument("--nbt", metavar="DIR", help="for NBT's controller: BMW's flash data (PSdZData)")
    p.add_argument("--units", metavar="LIST", help="evo, nbt or evo,nbt (default: nbt, and evo with --firmware)")
    p.add_argument("--check", action="store_true", help="only check this PC and the folders")
    p.add_argument("--rebuild", action="store_true", help="make the units' disks anew")
    p.add_argument("--no-manager", action="store_true", help="do not download NBT Manager")
    p.add_argument("--no-menu", action="store_true", help="no entries in the desktop's application menu")
    p.set_defaults(func=cmd_setup)


def add_get_manager_parser(sub: argparse._SubParsersAction) -> None:
    def fetch(args: argparse.Namespace) -> int:
        version = args.version or manager.newest_version()
        for x86 in (False, True):
            try:
                print(manager.fetch_release(version, x86=x86))
            except RuntimeError as exc:  # releases before 0.50 have no NBT file
                print(exc)
        return 0

    p = sub.add_parser("get-manager", help="Download an NBT Manager release (default: the newest)")
    p.add_argument("version", nargs="?", help="X.Y.Z")
    p.set_defaults(func=fetch)
