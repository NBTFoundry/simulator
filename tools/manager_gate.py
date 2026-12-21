#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The pre-release gate on a build of an NBT Manager checkout (default: ../manager).

Builds an Evo release of the checkout's HEAD as the release workflow does (launcher,
GUI, worker, plugin, capture shim, runner, self-test applications), signed with the
manager key, in ~/.cache/nbt-sim/manager-build/<commit>/ (the checkout is not
written to), then runs tests/verify_manager.py on it in the full image.

  QNX_ENV=... QNX_SCREEN_LIBDIR=... RHMI_LIBDIR=... python3 tools/manager_gate.py

  --manager DIR    the checkout (default ../manager)
  --release FILE   gate this release, build nothing
  --build-only     build, no gate

Keys (defaults in ~/.local/share/nbt-manager/keys): NBT_SIM_MANAGER_SIGNING_KEY
(manager-private.pem), NBT_SIM_MANAGER_KEY (manager-public.pem), NBT_SIM_APPS_KEY
(test-app-public.pem). The image: NBT_SIM_CACHE (default ~/.cache/nbt-sim-full).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEYS = os.path.expanduser("~/.local/share/nbt-manager/keys")


def git(checkout: str, *args: str) -> str:
    return subprocess.run(["git", "-C", checkout, *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def setting(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"manager_gate: set {name} (the manager's build needs it)")
    return value


def build(checkout: str) -> str:
    commit = git(checkout, "rev-parse", "--short", "HEAD")
    dirty = bool(git(checkout, "status", "--porcelain", "--untracked-files=no"))
    name = commit + ("-dirty" if dirty else "")
    out = os.path.expanduser(f"~/.cache/nbt-sim/manager-build/{name}")
    os.makedirs(out, exist_ok=True)
    qnx_env = setting("QNX_ENV")
    if os.path.isdir(qnx_env):
        qnx_env = os.path.join(qnx_env, "env.sh")
    keys = {
        "MANAGER_SIGNING_KEY": os.environ.get("NBT_SIM_MANAGER_SIGNING_KEY", os.path.join(KEYS, "manager-private.pem")),
        "MANAGER_PUBLIC_KEY": os.environ.get("NBT_SIM_MANAGER_KEY", os.path.join(KEYS, "manager-public.pem")),
        "APPS_PUBLIC_KEY": os.environ.get("NBT_SIM_APPS_KEY", os.path.join(KEYS, "test-app-public.pem")),
    }
    variables = dict(
        keys,
        QNX_ENV=qnx_env,
        QNX_SCREEN_LIBDIR=setting("QNX_SCREEN_LIBDIR"),
        RHMI_LIBDIR=setting("RHMI_LIBDIR"),
        BUILD_DIR=os.path.join(out, "build"),
        DIST_DIR=os.path.join(out, "dist"),
        MANAGER_VERSION=f"sim-{name}",
        # Above every published release's (a unit takes no older sequence), and growing.
        MANAGER_SEQUENCE=str(int(time.time())),
        MANAGER_COMPAT="nbt-evo-dev",
        # The capture shim is a component only when named (as tools/make_kit.py does).
        MANAGER_CAPTURE_LIB=os.path.join(out, "build", "libnbt-capture.so"),
    )
    make = " ".join(f"{k}='{v}'" for k, v in variables.items())
    log = os.path.join(out, "build.log")
    print(f"manager_gate: building {checkout} at {name} (log {log})", flush=True)
    with open(log, "w", encoding="utf-8") as fh:
        rc = subprocess.run(["bash", "-c", f". '{qnx_env}' && nice make -j{os.cpu_count() or 1} release {make}"],
                            cwd=checkout, stdout=fh, stderr=subprocess.STDOUT).returncode
    if rc != 0:
        tail = open(log, encoding="utf-8", errors="replace").read().splitlines()[-15:]
        raise SystemExit("manager_gate: the build failed:\n" + "\n".join(tail))
    release = os.path.join(out, "dist", "manager.nbtr")
    print(f"manager_gate: release {release}", flush=True)
    return release


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manager", default=os.path.join(os.path.dirname(ROOT), "manager"))
    parser.add_argument("--release")
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    release = os.path.abspath(args.release) if args.release else build(os.path.abspath(args.manager))
    if args.build_only:
        return 0
    env = dict(os.environ, NBT_SIM_EVO_RELEASE=release)
    env.setdefault("NBT_SIM_CACHE", os.path.expanduser("~/.cache/nbt-sim-full"))
    return subprocess.run([sys.executable, os.path.join(ROOT, "tests", "verify_manager.py")], env=env).returncode


if __name__ == "__main__":
    raise SystemExit(main())
