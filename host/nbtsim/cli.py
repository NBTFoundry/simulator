# SPDX-License-Identifier: MPL-2.0
"""CLI entrypoint for `nbt-sim`."""
from __future__ import annotations

import argparse
import os
import sys

from . import paths
from .app import add_parsers as add_app_parsers
from .gpu import gpu_rpc
from .init_cmd import run_init
from .qmp import QmpClient
from .snapshot import Snapshots
from .release_check import add_parser as add_release_check_parser
from .setup_cmd import add_get_manager_parser, add_parser as add_setup_parser
from .ssh_util import interactive_ssh
from .targets import TARGETS, get_target
from .use import add_parsers as add_use_parsers, state_of


def cmd_init(args: argparse.Namespace) -> int:
    target = get_target(args.target)
    cache = run_init(
        target=target,
        opt_dir=args.opt,
        etc_dir=args.etc,
        qnx_tools=args.qnx_env,
        cache_root=args.cache_root,
        minimal_opt=args.minimal_opt,
        full_opt=args.full_opt,
        rebuild_qcow2=not args.skip_qcow2,
        psdzdata=args.psdzdata,
    )
    print(f"Initialized target '{target.id}' in {cache}")
    return 0


def cmd_ssh(args: argparse.Namespace) -> int:
    target = get_target(args.target)
    st = state_of(args)
    remote = " ".join(args.command) if args.command else None
    return interactive_ssh(
        st["ssh_host"],
        int(st["ssh_port"]),
        target.default_ssh_user,
        target.default_ssh_password,
        remote_cmd=remote,
    )


def _snapshots(state: dict) -> Snapshots:
    return Snapshots(state["qmp_sock"], state.get("gpu_sock") or None, os.path.dirname(state["qmp_sock"]))


def cmd_snapshot(args: argparse.Namespace) -> int:
    st = state_of(args)
    snapshots = _snapshots(st)
    if args.action == "save":
        print(f"Saved snapshot '{args.name}' in {snapshots.save(args.name):.1f} ms")
    elif args.action == "load":
        print(f"Loaded snapshot '{args.name}' in {snapshots.load(args.name):.1f} ms")
    elif args.action == "delete":
        snapshots.delete(args.name)
        print(f"Deleted snapshot '{args.name}'")
    elif args.action == "list":
        for nm in snapshots.names():
            print(nm)
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    st = state_of(args)
    if args.snapshot:
        print(f"Reset to snapshot '{args.snapshot}' in {_snapshots(st).load(args.snapshot):.1f} ms")
        return 0
    with QmpClient(st["qmp_sock"], timeout=30.0) as q:
        q.system_reset()
        print("Issued QMP system_reset")
    return 0


def cmd_screenshot(args: argparse.Namespace) -> int:
    st = state_of(args)
    gpu_sock = st.get("gpu_sock")
    if not gpu_sock:
        raise SystemExit("Running instance was started with --no-gpu (no GPU control socket)")
    res = gpu_rpc(gpu_sock, {"cmd": "screenshot", "path": os.path.abspath(args.output)})
    if not res.get("ok"):
        raise SystemExit(f"Screenshot failed: {res.get('error', res)}")
    print(f"Saved {res['width']}x{res['height']} screenshot to {res['path']} (non_blank={res.get('non_blank')})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--target", default=argparse.SUPPRESS, choices=sorted(TARGETS),
                        help="the unit (default: NBT_SIM_TARGET, else the first of evo, nbt, entrynav2 set up here)")
    common.add_argument("--cache-root", default=argparse.SUPPRESS, help="Cache directory for images & keys")

    p = argparse.ArgumentParser(
        prog="nbt-sim",
        description="NBTFoundry simulator: BMW NBT EVO and NBT head units on a PC",
        parents=[common],
    )
    sub = p.add_subparsers(dest="subcmd", required=True)

    pi = sub.add_parser("init", parents=[common], help="Build guest image, SSH keys, and golden base.qcow2")
    pi.add_argument(
        "--opt",
        default=None,
        help="A copy of the unit's /opt (default: setup's; NBT without one has no controller)",
    )
    pi.add_argument(
        "--etc",
        default=None,
        help="A copy of the unit's /etc, which iDrive needs (default: setup's). Accounts and SSH keys "
        "are left out; the simulator's own files win",
    )
    pi.add_argument("--psdzdata", default=None, help="EntryNav2: BMW's flash data, the folder with swe/ (default: setup's)")
    pi.add_argument("--qnx-env", default=None, help="The QNX toolchain's folder (default: setup's)")
    pi.add_argument("--minimal-opt", action="store_true", help="NBT EVO without iDrive: a small image, quick to make")
    pi.add_argument("--full-opt", action="store_true", help="Include full /opt without pruning")
    pi.add_argument("--skip-qcow2", action="store_true", help="Reuse existing base.qcow2")
    pi.set_defaults(func=cmd_init)

    add_app_parsers(sub, common)
    add_use_parsers(sub, common)

    pssh = sub.add_parser("ssh", parents=[common], help="Connect to guest over SSH")
    pssh.add_argument("--profile", default="stock")
    pssh.add_argument("command", nargs=argparse.REMAINDER)
    pssh.set_defaults(func=cmd_ssh)

    psn = sub.add_parser("snapshot", parents=[common], help="Manage QMP VM snapshots")
    psn.add_argument("--profile", default="stock")
    psn.add_argument("action", choices=["save", "load", "list", "delete"])
    psn.add_argument("name", nargs="?", default="clean-boot")
    psn.set_defaults(func=cmd_snapshot)

    pr = sub.add_parser("reset", parents=[common], help="Reset VM (via snapshot or QMP system_reset)")
    pr.add_argument("--profile", default="stock")
    pr.add_argument("--snapshot", default="")
    pr.set_defaults(func=cmd_reset)

    psc = sub.add_parser("screenshot", parents=[common], help="Capture compositor PNG/BMP screenshot")
    psc.add_argument("--profile", default="stock")
    psc.add_argument("output", help="Destination PNG or BMP file path")
    psc.set_defaults(func=cmd_screenshot)
    add_setup_parser(sub)
    add_get_manager_parser(sub)
    add_release_check_parser(sub)
    return p


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    args = build_parser().parse_args(argv)
    args.argv = argv
    if not hasattr(args, "target"):
        args.target = os.environ.get("NBT_SIM_TARGET") or (paths.default_unit() if args.subcmd != "init" else "evo")
        if args.target not in TARGETS:
            print(f"nbt-sim: NBT_SIM_TARGET={args.target}: it takes one of {', '.join(sorted(TARGETS))}", file=sys.stderr)
            return 1
    if not hasattr(args, "cache_root"):
        # NBT EVO with iDrive has a folder of its own, taken when it is there.
        if args.subcmd != "init" or os.environ.get("NBT_SIM_CACHE"):
            args.cache_root = paths.image_root(args.target)
        else:
            args.cache_root = paths.FULL_CACHE_ROOT if args.target == "evo" and not args.minimal_opt else paths.CACHE_ROOT
    try:
        return args.func(args)
    except (RuntimeError, OSError) as exc:
        print(f"nbt-sim: {exc}", file=sys.stderr)
        return 1
