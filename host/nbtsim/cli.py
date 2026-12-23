# SPDX-License-Identifier: MPL-2.0
"""CLI entrypoint for `nbt-sim`."""
from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time

from . import paths
from .app import add_parsers as add_app_parsers
from .gpu import gpu_rpc
from .init_cmd import run_init, target_cache_dir
from .qemu import SimSupervisor, _run_dir
from .qmp import QmpClient
from .snapshot import Snapshots
from .release_check import add_parser as add_release_check_parser
from .setup_cmd import add_get_manager_parser, add_parser as add_setup_parser
from .ssh_util import interactive_ssh, wait_for_ssh
from .targets import TARGETS, get_target


def _state_path(cache_dir: str, profile: str) -> str:
    return os.path.join(_run_dir(cache_dir, profile), "state.json")


def _load_state(cache_dir: str, profile: str) -> dict:
    p = _state_path(cache_dir, profile)
    if not os.path.exists(p):
        raise SystemExit(f"No running instance for profile '{profile}' (missing {p})")
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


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


def cmd_up(args: argparse.Namespace) -> int:
    target = get_target(args.target)
    ssh_port = args.ssh_port or target.default_ssh_port
    enable_gpu = not args.no_gpu
    headless_gpu = args.headless or not bool(os.environ.get("DISPLAY"))
    sup = SimSupervisor(
        target=target,
        profile=args.profile,
        cache_root=args.cache_root,
        ssh_port=ssh_port,
        autostart_ssh=not args.no_autostart_ssh,
        fresh_overlay=args.fresh,
        enable_gpu=enable_gpu,
        headless_gpu=headless_gpu,
        snapshot=args.snapshot,
    )
    sup.start()
    os.makedirs(sup.run_dir, exist_ok=True)
    with open(_state_path(sup.cache_dir, args.profile), "w", encoding="utf-8") as f:
        json.dump(
            {
                "target": target.id,
                "profile": args.profile,
                "pid": sup.proc.pid if sup.proc else 0,
                "ssh_host": target.default_ssh_host,
                "ssh_port": ssh_port,
                "qmp_sock": sup.qmp_sock,
                "gpu_sock": sup.gpu_sock if enable_gpu else "",
                "shm_path": sup.shm_path,
                "serial_log": sup.serial_log_path,
            },
            f,
            indent=2,
        )

    def _handle_sig(_sig: int, _frame: object) -> None:
        sup.stop()
        raise SystemExit(0)

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    try:
        sup.wait_for_boot(min_count=1, timeout=90.0)
        if not args.no_autostart_ssh:
            ok = wait_for_ssh(
                target.default_ssh_host,
                ssh_port,
                target.default_ssh_user,
                target.default_ssh_password,
                timeout=30.0,
            )
            print(
                f"{target.display_name} [{args.profile}] ready "
                f"(SSH {target.default_ssh_host}:{ssh_port} {'UP' if ok else 'PENDING'})"
            )
        else:
            print(f"{target.display_name} [{args.profile}] ready (OPT_DEBUG stopped)")
        print(f"Serial log: {sup.serial_log_path}")
        print(f"QMP socket: {sup.qmp_sock}", flush=True)
        while sup.proc and sup.proc.poll() is None:
            time.sleep(0.5)
    finally:
        sup.stop()
        sp = _state_path(sup.cache_dir, args.profile)
        if os.path.exists(sp):
            os.unlink(sp)
    return 0


def cmd_down(args: argparse.Namespace) -> int:
    target = get_target(args.target)
    cache = target_cache_dir(target, args.cache_root)
    st = _load_state(cache, args.profile)
    with QmpClient(st["qmp_sock"], timeout=5.0) as q:
        q.quit()
    print(f"Stopped {target.id}/{args.profile}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    target = get_target(args.target)
    cache = target_cache_dir(target, args.cache_root)
    st = _load_state(cache, args.profile)
    with QmpClient(st["qmp_sock"], timeout=5.0) as q:
        qs = q.query_status()
    print(json.dumps({**st, "qmp_status": qs}, indent=2))
    return 0


def cmd_ssh(args: argparse.Namespace) -> int:
    target = get_target(args.target)
    cache = target_cache_dir(target, args.cache_root)
    st = _load_state(cache, args.profile)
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
    target = get_target(args.target)
    cache = target_cache_dir(target, args.cache_root)
    st = _load_state(cache, args.profile)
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
    target = get_target(args.target)
    cache = target_cache_dir(target, args.cache_root)
    st = _load_state(cache, args.profile)
    if args.snapshot:
        print(f"Reset to snapshot '{args.snapshot}' in {_snapshots(st).load(args.snapshot):.1f} ms")
        return 0
    with QmpClient(st["qmp_sock"], timeout=30.0) as q:
        q.system_reset()
        print("Issued QMP system_reset")
    return 0


def cmd_screenshot(args: argparse.Namespace) -> int:
    target = get_target(args.target)
    cache = target_cache_dir(target, args.cache_root)
    st = _load_state(cache, args.profile)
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
    common.add_argument("--target", default=argparse.SUPPRESS, choices=sorted(TARGETS), help="Head unit target")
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

    pu = sub.add_parser("up", parents=[common], help="Start QEMU simulator instance (foreground)")
    pu.add_argument("--profile", default="stock")
    pu.add_argument("--ssh-port", type=int, default=0)
    pu.add_argument("--no-autostart-ssh", action="store_true")
    pu.add_argument("--fresh", action="store_true", help="Discard previous CoW overlay")
    pu.add_argument("--snapshot", default="", help="Go on from this snapshot of the profile instead of booting")
    pu.add_argument("--no-gpu", action="store_true", help="Do not launch host nbt-sim-gpu compositor")
    pu.add_argument("--headless", action="store_true", help="Run host GPU compositor offscreen (Mesa surfaceless)")
    pu.set_defaults(func=cmd_up)

    pd = sub.add_parser("down", parents=[common], help="Stop running simulator instance")
    pd.add_argument("--profile", default="stock")
    pd.set_defaults(func=cmd_down)

    ps = sub.add_parser("status", parents=[common], help="Show simulator status")
    ps.add_argument("--profile", default="stock")
    ps.set_defaults(func=cmd_status)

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
    add_app_parsers(sub, common)
    add_release_check_parser(sub)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not hasattr(args, "target"):
        args.target = "evo"
    if not hasattr(args, "cache_root"):
        # NBT EVO with iDrive has a folder of its own, taken when it is there.
        full = args.subcmd == "init" and args.target == "evo" and not args.minimal_opt
        args.cache_root = paths.FULL_CACHE_ROOT if full else (
            paths.CACHE_ROOT if args.subcmd == "init" else paths.image_root(args.target))
    return args.func(args)
