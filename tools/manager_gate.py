#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The pre-release gate on a build of an NBT Manager checkout (default: ../manager).

Builds a release of the checkout's HEAD as the release workflow does (launcher, GUI,
worker, plugin, runner; on NBT EVO the capture shim and the self-test applications
too), signed with the manager key, in ~/.cache/nbt-sim/manager-build/<commit>[-x86]/
(the checkout is not written to; builds not used for a day go), then gates it: NBT EVO with tests/verify_manager.py
in the full image, NBT (--target nbt) with tests/verify_nbt.py and verify_nbt_idrive.py, EntryNav2 (--target
entrynav2) with tests/verify_entrynav2_manager.py.

  QNX_ENV=... QNX_SCREEN_LIBDIR=... RHMI_LIBDIR=... python3 tools/manager_gate.py
  QNX_ENV=... QNX_SCREEN_LIBDIR_X86=... RHMI_LIBDIR_X86=... python3 tools/manager_gate.py --target nbt
  NBT_TOOLCHAIN=<the NBT toolchain with its Linux target> python3 tools/manager_gate.py --target entrynav2

  --target UNIT    evo: NBT EVO (default); entrynav2; or nbt: NBT (x86; the unit's libraries in
                   QNX_SCREEN_LIBDIR_X86 and RHMI_LIBDIR_X86, as the release workflow)
  --manager DIR    the checkout (default ../manager)
  --release FILE   gate this release, build nothing
  --build-only     build, no gate

Keys (defaults in ~/.local/share/nbt-manager/keys): NBT_SIM_MANAGER_SIGNING_KEY
(manager-private.pem), NBT_SIM_MANAGER_KEY (manager-public.pem), NBT_SIM_APPS_KEY
(test-app-public.pem). The image: NBT_SIM_CACHE (default ~/.cache/nbt-sim-full on
Evo, ~/.cache/nbt-sim on NBT, which runs under the QEMU lock
/tmp/user/<uid>/nbt-qnx-vm.lock as every QNX VM of this machine).
"""
from __future__ import annotations

import argparse
import glob
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILDS = os.path.expanduser("~/.cache/nbt-sim/manager-build")
OLD = 24 * 3600.0  # seconds since a build was made, or made again
KEYS = os.path.expanduser("~/.local/share/nbt-manager/keys")


def git(checkout: str, *args: str) -> str:
    return subprocess.run(["git", "-C", checkout, *args], check=True, capture_output=True,
                          text=True).stdout.strip()


# What each unit's build needs from the environment, all of it files or folders.
SETTINGS = {
    "evo": ("QNX_ENV", "QNX_SCREEN_LIBDIR", "RHMI_LIBDIR"),
    "nbt": ("QNX_ENV", "QNX_SCREEN_LIBDIR_X86", "RHMI_LIBDIR_X86"),
    "entrynav2": ("NBT_TOOLCHAIN",),
}


def setting(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"manager_gate: set {name} (the manager's build needs it)")
    if not os.path.exists(value):
        raise SystemExit(f"manager_gate: {name} names {value}, which does not exist")
    return value


def check_settings(targets: list[str]) -> None:
    """Every setting of these units' builds, before the first build: a wrong one shows minutes later there."""
    for target in targets:
        for name in SETTINGS[target]:
            setting(name)


def run_logged(command: list[str], checkout: str, log: str, mode: str = "w") -> None:
    with open(log, mode, encoding="utf-8") as fh:
        rc = subprocess.run(command, cwd=checkout, stdout=fh, stderr=subprocess.STDOUT).returncode
    if rc != 0:
        tail = open(log, encoding="utf-8", errors="replace").read().splitlines()[-15:]
        raise SystemExit("manager_gate: the build failed:\n" + "\n".join(tail))


def apps_key() -> str:
    return os.environ.get("NBT_SIM_APPS_KEY", os.path.join(KEYS, "test-app-public.pem"))


def build_linux(checkout: str, out: str, name: str, key: str) -> str:
    """EntryNav2's programs (the manager's linux.mk), packed as its release."""
    toolchain, log = setting("NBT_TOOLCHAIN"), os.path.join(out, "build.log")
    built, release = os.path.join(out, "build", "entrynav2"), os.path.join(out, "manager.nbtr")
    print(f"manager_gate: building {checkout} at {name} for EntryNav2 (log {log})", flush=True)
    run_logged(["nice", "make", f"-j{os.cpu_count() or 1}", "linux", f"NBT_TOOLCHAIN={toolchain}",
                f"APPS_PUBLIC_KEY={apps_key()}", f"BUILD_DIR={os.path.join(out, 'build')}"], checkout, log)
    if os.path.exists(release):  # this commit was built before; the packer never overwrites
        os.unlink(release)
    run_logged([sys.executable, "-B", os.path.join(checkout, "tools", "package_release.py"),
                "--launcher", f"{built}/nbt-manager-launcher", "--gui", f"{built}/nbt-manager-gui",
                "--worker", f"{built}/nbt-managerd", "--plugin-dir", f"{built}/NbtManager",
                "--component", f"runner={built}/nbt-runner", "--platform", "linux3.12-armv7hf", "--key", key,
                "--output", release, "--version", f"sim-{name}", "--sequence", str(int(time.time())),
                "--compat", "nbt-evo-dev"], checkout, log, "a")
    print(f"manager_gate: release {release}", flush=True)
    return release


def tidy(out: str) -> None:
    """A commit's build without what only the next one of the same files would use, two thirds of it: its
    release, its programs with their symbols and its log stay."""
    for folder, _, files in os.walk(os.path.join(out, "build")):
        for name in files:
            if name.endswith((".o", ".a", ".d")):
                os.unlink(os.path.join(folder, name))


def in_use(folder: str) -> bool:
    """Whether a program was started with something of the folder, in its words or its environment."""
    for path in (*glob.glob("/proc/[0-9]*/cmdline"), *glob.glob("/proc/[0-9]*/environ")):
        try:
            with open(path, "rb") as fh:
                if folder.encode() + b"/" in fh.read():
                    return True
        except OSError:  # it ended, or is another user's
            pass
    return False


def clean(builds: str) -> list[str]:
    """The builds of commits nobody made or used for a day removed (each takes 60 to 400 MB); their names."""
    gone = []
    for name in sorted(os.listdir(builds)):
        folder = os.path.join(builds, name)
        if not re.fullmatch(r"[0-9a-f]{7,40}(-dirty)?(-x86|-entrynav2)?", name) or os.path.islink(folder):
            continue
        try:
            if time.time() - os.path.getmtime(folder) < OLD or in_use(folder):
                continue
        except OSError:  # another build cleans up too
            continue
        shutil.rmtree(folder, ignore_errors=True)
        gone.append(name)
    if gone:
        print(f"manager_gate: {len(gone)} builds older than a day removed", flush=True)
    return gone


def build(checkout: str, target: str) -> str:
    """The release of the checkout's HEAD for the unit; its path."""
    out, release = _build(checkout, target)
    clean(os.path.dirname(out))
    if not os.path.basename(out).removesuffix("-x86").removesuffix("-entrynav2").endswith("-dirty"):
        tidy(out)
    return release


def _build(checkout: str, target: str) -> tuple[str, str]:
    commit = git(checkout, "rev-parse", "--short", "HEAD")
    dirty = bool(git(checkout, "status", "--porcelain", "--untracked-files=no"))
    name = commit + ("-dirty" if dirty else "")
    x86 = target == "nbt"
    out = os.path.join(BUILDS, name + {"evo": "", "nbt": "-x86", "entrynav2": "-entrynav2"}[target])
    os.makedirs(out, exist_ok=True)
    os.utime(out)  # in use from now on, also when it was made before (clean)
    signing_key = os.environ.get("NBT_SIM_MANAGER_SIGNING_KEY", os.path.join(KEYS, "manager-private.pem"))
    if target == "entrynav2":
        return out, build_linux(checkout, out, name, signing_key)
    qnx_env = setting("QNX_ENV")
    if os.path.isdir(qnx_env):
        qnx_env = os.path.join(qnx_env, "env.sh")
    keys = {
        "MANAGER_SIGNING_KEY": signing_key,
        "MANAGER_PUBLIC_KEY": os.environ.get("NBT_SIM_MANAGER_KEY", os.path.join(KEYS, "manager-public.pem")),
        "APPS_PUBLIC_KEY": apps_key(),
    }
    variables = dict(
        keys,
        QNX_ENV=qnx_env,
        QNX_CPU="x86" if x86 else "armle-v7",
        # The unit's libraries, linked against (each unit has its own).
        QNX_SCREEN_LIBDIR=setting("QNX_SCREEN_LIBDIR_X86" if x86 else "QNX_SCREEN_LIBDIR"),
        RHMI_LIBDIR=setting("RHMI_LIBDIR_X86" if x86 else "RHMI_LIBDIR"),
        BUILD_DIR=os.path.join(out, "build"),
        DIST_DIR=os.path.join(out, "dist"),
        MANAGER_VERSION=f"sim-{name}",
        # Above every published release's (a unit takes no older sequence), and growing.
        MANAGER_SEQUENCE=str(int(time.time())),
        MANAGER_COMPAT="nbt-evo-dev",
    )
    if not x86:
        # The capture shim is a component only when named (as tools/make_kit.py does);
        # it hooks NBT EVO's DSI library, NBT's release has none.
        variables["MANAGER_CAPTURE_LIB"] = os.path.join(out, "build", "libnbt-capture.so")
    make = " ".join(f"{k}='{v}'" for k, v in variables.items())
    log = os.path.join(out, "build.log")
    print(f"manager_gate: building {checkout} at {name} (log {log})", flush=True)
    # The system's make: the QNX environment puts its GNU Make 3.81 first in PATH, and
    # the SDK's rules need a newer one (target-specific `private` variables).
    host_make = shutil.which("make") or "make"
    run_logged(["bash", "-c", f". '{qnx_env}' && nice '{host_make}' -j{os.cpu_count() or 1} release {make}"], checkout, log)
    release = os.path.join(out, "dist", "manager-x86.nbtr" if x86 else "manager.nbtr")
    print(f"manager_gate: release {release}", flush=True)
    return out, release


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", choices=("evo", "nbt", "entrynav2"), default="evo")
    parser.add_argument("--manager", default=os.path.join(os.path.dirname(ROOT), "manager"))
    parser.add_argument("--release")
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    release = os.path.abspath(args.release) if args.release else build(os.path.abspath(args.manager), args.target)
    if args.build_only:
        return 0
    if args.target == "entrynav2":
        return subprocess.run([sys.executable, os.path.join(ROOT, "tests", "verify_entrynav2_manager.py")],
                              env=dict(os.environ, NBT_SIM_ENTRYNAV2_RELEASE=release)).returncode
    if args.target == "nbt":
        env = dict(os.environ, NBT_SIM_X86_RELEASE=release)
        sys.path.insert(0, os.path.join(ROOT, "host"))
        from nbtsim.manager import newest_release  # noqa: E402

        evo = newest_release("evo")  # for the check that the unit refuses it
        if evo:
            env.setdefault("NBT_SIM_EVO_RELEASE", evo)
        lock = f"/tmp/user/{os.getuid()}/nbt-qnx-vm.lock"
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        return max(subprocess.run(["flock", lock, sys.executable, os.path.join(ROOT, "tests", test)], env=env).returncode
                   for test in ("verify_nbt.py", "verify_nbt_idrive.py"))
    env = dict(os.environ, NBT_SIM_EVO_RELEASE=release)
    env.setdefault("NBT_SIM_CACHE", os.path.expanduser("~/.cache/nbt-sim-full"))
    return subprocess.run([sys.executable, os.path.join(ROOT, "tests", "verify_manager.py")], env=env).returncode


if __name__ == "__main__":
    raise SystemExit(main())
