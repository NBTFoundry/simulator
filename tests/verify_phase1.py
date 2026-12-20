#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Live end-to-end Phase 1 verification gate for NBTFoundry simulator."""
from __future__ import annotations

import hashlib
import mmap
import os
import secrets
import struct
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))

from nbtsim.init_cmd import DEFAULT_CACHE_ROOT  # noqa: E402
from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.ssh_util import run_ssh, wait_for_ssh  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402

MANAGER_RELEASE = "../manager/build/kit-release/manager.nbtr"
MANAGER_PUBKEY = os.path.expanduser("~/.local/share/nbt-manager/keys/manager-public.pem")
INSTALLER_TARGET_PROBE = (
    "uname -s && uname -n && "
    "if test -d /opt/hmi/ID5/data/ro/Plugins || test -d /fs/sda0/opt; then echo direct; "
    "elif test -d /net/hu-omap/opt/hmi/ID5/data/ro/Plugins || test -d /net/hu-omap/fs/sda0/opt; then echo hu-omap; "
    "elif test -d /opt/hmi/data/ro/Plugins; then echo direct; else echo other; fi"
)
INSTALLER_UNIT_CMD = (
    "uname -p; if test -r /opt/sys/etc/nbt_version.txt; then cat /opt/sys/etc/nbt_version.txt; echo; fi; "
    "if test -e /opt/conn/bin/wifidir_app; then echo wifi-direct; fi; echo nbt-unit-end"
)


def extract_release_info(nbtr_path: str) -> tuple[bytes, str, str]:
    """Return (launcher_bytes, compat, sha256_hex) from an NBTRLS1/2/3 release."""
    raw = open(nbtr_path, "rb").read()
    magic = raw[:8]
    if magic not in (b"NBTRLS1\n", b"NBTRLS2\n", b"NBTRLS3\n"):
        raise RuntimeError(f"Unsupported release format magic: {magic!r}")
    manifest_len, sig_len = struct.unpack(">II", raw[8:16])
    manifest = raw[16 : 16 + manifest_len].decode("utf-8")
    kv = {}
    for line in manifest.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k] = v
    launcher_size = int(kv["launcher_size"])
    compat = kv["compat"]
    payload_off = 16 + manifest_len + sig_len
    launcher = raw[payload_off : payload_off + launcher_size]
    sha = hashlib.sha256(launcher).hexdigest()
    if sha != kv["launcher_sha256"]:
        raise RuntimeError("Embedded launcher SHA-256 mismatch")
    return launcher, compat, hashlib.sha256(raw).hexdigest()


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS: {msg}", flush=True)


def ssh_ok(sup: SimSupervisor, cmd: str, stdin_data: bytes | None = None, login: bool = True, timeout: float = 60.0) -> str:
    res = run_ssh(
        host=sup.target.default_ssh_host,
        port=sup.ssh_port,
        user=sup.target.default_ssh_user,
        password=sup.target.default_ssh_password,
        command=cmd,
        stdin_data=stdin_data,
        login_shell=login,
        timeout=timeout,
    )
    out = res.stdout.decode("utf-8", errors="replace").replace("\r", "")
    err = res.stderr.decode("utf-8", errors="replace").replace("\r", "")
    if res.returncode != 0:
        raise RuntimeError(f"SSH command failed (rc={res.returncode}): {cmd}\nSTDOUT:\n{out}\nSTDERR:\n{err}")
    return out


def ssh_rc(sup: SimSupervisor, cmd: str, login: bool = True, timeout: float = 30.0) -> tuple[int, str, str]:
    res = run_ssh(
        host=sup.target.default_ssh_host,
        port=sup.ssh_port,
        user=sup.target.default_ssh_user,
        password=sup.target.default_ssh_password,
        command=cmd,
        login_shell=login,
        timeout=timeout,
    )
    return (
        res.returncode,
        res.stdout.decode("utf-8", errors="replace").replace("\r", ""),
        res.stderr.decode("utf-8", errors="replace").replace("\r", ""),
    )


def test_opt_debug(target_id: str, cache_root: str) -> None:
    print("\n=== Gate 1: OPT_DEBUG SSH activation (devctl 0x800c050f) ===", flush=True)
    target = get_target(target_id)
    sup = SimSupervisor(target, profile="verify-opt-debug", cache_root=cache_root, ssh_port=2224, autostart_ssh=False, fresh_overlay=True)
    sup.start()
    try:
        sup.wait_for_boot(min_count=1, timeout=90.0)
        time.sleep(1.0)
        check(not wait_for_ssh(target.default_ssh_host, 2224, target.default_ssh_user, target.default_ssh_password, timeout=3.0),
              "SSH closed before OPT_DEBUG RUN")
        sup.send_serial("starter-ctl run 0 0")
        check(wait_for_ssh(target.default_ssh_host, 2224, target.default_ssh_user, target.default_ssh_password, timeout=20.0),
              "OPT_DEBUG RUN (devctl 0x800c050f) opened SSH")
    finally:
        sup.stop()


def test_main_flow(target_id: str, cache_root: str) -> None:
    target = get_target(target_id)
    sup = SimSupervisor(target, profile="verify-main", cache_root=cache_root, ssh_port=2222, autostart_ssh=True, fresh_overlay=True)
    sup.start()
    try:
        print("\n=== Gate 2: Auto-boot, RAM, Target Probe & Unit Check ===", flush=True)
        sup.wait_for_boot(min_count=1, timeout=90.0)
        check(wait_for_ssh(target.default_ssh_host, 2222, target.default_ssh_user, target.default_ssh_password, timeout=30.0),
              "SSH reachable on 127.0.0.1:2222")

        probe = ssh_ok(sup, INSTALLER_TARGET_PROBE).strip().splitlines()
        check(probe == ["QNX", "hu-omap", "direct"], f"Installer TARGET_PROBE == {probe}")

        unit_out = ssh_ok(sup, INSTALLER_UNIT_CMD)
        check("armle" in unit_out and "NBTevo_" in unit_out and "nbt-unit-end" in unit_out,
              f"Installer unit::COMMAND ok: {unit_out.strip()!r}")

        info = ssh_ok(sup, "pidin info")
        check("1536Mb" in info or "1024Mb" in info, f"RAM >= 1024 MB: {info.splitlines()[0]}")

        print("\n=== Gate 3: ivshmem-plain BAR2 via /dev/pci ===", flush=True)
        seq = 0x1234ABCD
        with open(sup.shm_path, "r+b") as f:
            mm = mmap.mmap(f.fileno(), 4096)
            struct.pack_into("<II", mm, 0, 0x4E425448, seq)
            mm.flush()
            out = ssh_ok(sup, "ivshmem-probe --check-host")
            check("IVSHMEM: PASS" in out, f"ivshmem-probe output: {out.strip()}")
            gmagic, greply = struct.unpack_from("<II", mm, 8)
            mm.close()
        check(gmagic == 0x4E425447 and greply == (seq ^ 0xA5A55A5A),
              f"Host read back guest magic={gmagic:#x} reply={greply:#x}")

        print("\n=== Gate 4: QMP Snapshots (savevm / loadvm) ===", flush=True)
        with sup.qmp() as q:
            save_ms = q.savevm("clean-boot")
        print(f"  savevm clean-boot: {save_ms:.1f} ms", flush=True)
        ssh_ok(sup, "echo marker > /var/opt/nbt_sim_marker && test -f /var/opt/nbt_sim_marker && echo MARKED")
        with sup.qmp() as q:
            load_ms = q.loadvm("clean-boot")
        print(f"  loadvm clean-boot: {load_ms:.1f} ms", flush=True)
        check(wait_for_ssh(target.default_ssh_host, 2222, target.default_ssh_user, target.default_ssh_password, timeout=15.0),
              "SSH live after loadvm")
        rc, _, _ = ssh_rc(sup, "test ! -e /var/opt/nbt_sim_marker")
        check(rc == 0, "loadvm rolled back /var/opt/nbt_sim_marker")

        print("\n=== Gate 5: Real qnx6 RO/RW remount (/net/hu-omap/fs/sda0 & /fs/sda0) ===", flush=True)
        rc_ro, _, _ = ssh_rc(sup, "touch /opt/hmi/ID5/data/ro/.ro_test")
        check(rc_ro != 0, "/opt/hmi/ID5/data/ro is read-only at boot")
        out_rw = ssh_ok(sup, "mount -uw /net/hu-omap/fs/sda0 && echo OK")
        check("OK" in out_rw, "mount -uw /net/hu-omap/fs/sda0 succeeded")
        ssh_ok(sup, "touch /opt/hmi/ID5/data/ro/.rw_test && rm /opt/hmi/ID5/data/ro/.rw_test && echo WROTE")
        out_ur = ssh_ok(sup, "mount -ur /net/hu-omap/fs/sda0 && echo OK")
        check("OK" in out_ur, "mount -ur /net/hu-omap/fs/sda0 succeeded")
        rc_ro2, _, _ = ssh_rc(sup, "touch /opt/hmi/ID5/data/ro/.ro_test2")
        check(rc_ro2 != 0, "/opt/hmi/ID5/data/ro is read-only again after mount -ur")

        print("\n=== Gate 6: Real NBT Manager Installer Bootstrap Flow ===", flush=True)
        launcher_bytes, compat, rel_sha = extract_release_info(MANAGER_RELEASE)
        key_bytes = open(MANAGER_PUBKEY, "rb").read()
        rel_bytes = open(MANAGER_RELEASE, "rb").read()
        staging = f"/tmp/nbt-manager-{secrets.token_hex(16)}"

        out = ssh_ok(sup, "mount -uw /net/hu-omap/fs/sda0 && echo OK")
        check("OK" in out, "Installer step 1: remount RW")
        out = ssh_ok(
            sup,
            f"umask 077; mkdir {staging} && cat > {staging}/launcher && chmod 700 {staging}/launcher && echo READY",
            stdin_data=launcher_bytes,
            timeout=60.0,
        )
        check("READY" in out, "Installer step 2: uploaded embedded launcher")

        boot_cmd = f"{staging}/launcher --bootstrap-manager {len(key_bytes)} {len(rel_bytes)} {compat} {rel_sha}"
        out = ssh_ok(sup, boot_cmd, stdin_data=key_bytes + rel_bytes, timeout=120.0)
        check("INSTALLED" in out, f"Installer step 3: --bootstrap-manager -> {out.strip()!r}")

        ref_rc, ref_out, ref_err = ssh_rc(sup, f"{staging}/launcher --refresh-setup", timeout=120.0)
        check(
            ref_rc == 0 and "REFRESHED plugin" in ref_out and "refused" not in ref_err.lower(),
            f"Installer step 4: --refresh-setup -> rc={ref_rc} out={ref_out.strip()!r} err={ref_err.strip()!r}",
        )

        ssh_ok(sup, f"rm -rf {staging}; test ! -e {staging} && echo CLEAN")
        out = ssh_ok(sup, "mount -ur /net/hu-omap/fs/sda0 && echo OK")
        check("OK" in out, "Installer step 5: remount RO")

        # Verify plugin, manager root, capture shim, hmi.env, and starter.cfg
        ls_plug = ssh_ok(sup, "ls -1 /opt/hmi/ID5/data/ro/Plugins/NbtManager")
        for expected in ("libNbtManager.so", "NbtManager.manifest", "NbtManager.xml", "NbtManager_ALL_Texts.zip", "NbtManager_ALL_Images.zip"):
            check(expected in ls_plug, f"Plugin file present: {expected}")
        ssh_ok(sup, "test -f /var/opt/nbt-manager/state/manager/libnbt-capture.so && test -f /var/opt/nbt-manager/state/manager/hmi.env && test -f /var/opt/nbt-manager/state/manager/starter.cfg.orig && echo SHIM_OK")
        cfg_hit = ssh_ok(sup, "cat /opt/sys/etc/starter.cfg")
        check("<EnvFile>/var/opt/nbt-manager/state/manager/hmi.env</EnvFile>" in cfg_hit,
              "starter.cfg atomically updated with <EnvFile>")

        print("\n=== Gate 7: OnOffDSICommander appreset Reboot & Persistence ===", flush=True)
        prev_boots = sup.boot_count()
        try:
            ssh_rc(sup, "OnOffDSICommander appreset", timeout=5.0)
        except subprocess.TimeoutExpired:
            pass  # QMP system_reset drops the guest TCP socket without FIN/RST
        sup.wait_for_boot(min_count=prev_boots + 1, timeout=90.0)
        check(wait_for_ssh(target.default_ssh_host, 2222, target.default_ssh_user, target.default_ssh_password, timeout=30.0),
              "VM rebooted cleanly via appreset and SSH reconnected")

        rc_ro3, _, _ = ssh_rc(sup, "touch /opt/hmi/ID5/data/ro/.ro_after_reboot")
        check(rc_ro3 != 0, "/fs/sda0 is RO again after reboot")
        cfg_post = ssh_ok(sup, "cat /opt/sys/etc/starter.cfg")
        check("<EnvFile>/var/opt/nbt-manager/state/manager/hmi.env</EnvFile>" in cfg_post,
              "starter.cfg <EnvFile> persisted across appreset reboot")
        ssh_ok(sup, "test -f /opt/hmi/ID5/data/ro/Plugins/NbtManager/libNbtManager.so && test -f /var/opt/nbt-manager/state/manager/libnbt-capture.so && echo PERSIST_OK")
        check(True, "Plugin and /var/opt/nbt-manager persisted across appreset reboot")

        print("\n=== Gate 8: --refresh-setup & --remove-capture ===", flush=True)
        ssh_ok(sup, "mount -uw /net/hu-omap/fs/sda0 && echo OK")
        out_ref = ssh_ok(sup, "/var/opt/nbt-manager/manager/nbt-manager-launcher --refresh-setup", timeout=120.0)
        check("REFRESHED" in out_ref, f"--refresh-setup (idempotent) -> {out_ref.strip()!r}")
        out_rem = ssh_ok(sup, "/var/opt/nbt-manager/manager/nbt-manager-launcher --remove-capture", timeout=60.0)
        check("CAPTURE_REMOVED" in out_rem, f"--remove-capture -> {out_rem.strip()!r}")
        cfg_restored = ssh_ok(sup, "cat /opt/sys/etc/starter.cfg")
        check("<EnvFile/>" in cfg_restored and "hmi.env</EnvFile>" not in cfg_restored,
              "starter.cfg restored to stock <EnvFile/> after --remove-capture")
        rc_shim_gone, _, _ = ssh_rc(sup, "test ! -e /var/opt/nbt-manager/state/manager/libnbt-capture.so")
        check(rc_shim_gone == 0, "libnbt-capture.so absent after --remove-capture")
        ssh_ok(sup, "mount -ur /net/hu-omap/fs/sda0 && echo OK")

        print("\n=== Gate 9: Snapshot Reset Back to Stock ===", flush=True)
        with sup.qmp() as q:
            reset_ms = q.loadvm("clean-boot")
        check(wait_for_ssh(target.default_ssh_host, 2222, target.default_ssh_user, target.default_ssh_password, timeout=15.0),
              f"SSH live after snapshot reset ({reset_ms:.1f} ms)")
        rc_gone, _, _ = ssh_rc(sup, "test ! -e /var/opt/nbt-manager")
        check(rc_gone == 0, "/var/opt/nbt-manager absent after clean-boot snapshot restore")
        rc_plug_gone, _, _ = ssh_rc(sup, "test ! -e /opt/hmi/ID5/data/ro/Plugins/NbtManager")
        check(rc_plug_gone == 0, "/opt/hmi/ID5/data/ro/Plugins/NbtManager absent after clean-boot snapshot restore")
        cfg_clean = ssh_ok(sup, "cat /opt/sys/etc/starter.cfg")
        check("<EnvFile/>" in cfg_clean and "hmi.env</EnvFile>" not in cfg_clean,
              "starter.cfg stock after clean-boot snapshot restore")

        print("\nALL PHASE 1 GATES PASSED!", flush=True)
    finally:
        sup.stop()


def main() -> int:
    target_id = os.environ.get("NBT_SIM_TARGET", "evo")
    cache_root = os.environ.get("NBT_SIM_CACHE", DEFAULT_CACHE_ROOT)
    test_opt_debug(target_id, cache_root)
    test_main_flow(target_id, cache_root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
