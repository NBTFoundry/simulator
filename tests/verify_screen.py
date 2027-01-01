#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The picture, live: the display stand-ins and NBT Manager's menu on them.

The manager: NBT_SIM_EVO_RELEASE, else the newest ~/.cache/nbt-sim/releases/nbt-manager-<version>.nbtr
(tools/manager_gate.py --build-only makes one of a manager checkout).
"""
from __future__ import annotations

import hashlib
import os
import secrets
import struct
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))

from nbtsim.paths import image_root  # noqa: E402
from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.ssh_util import run_ssh, wait_for_ssh  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "tests"))
from simtest import evo_release, manager_public_key  # noqa: E402



def extract_release_info(nbtr_path: str) -> tuple[bytes, str, str]:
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
    if hashlib.sha256(launcher).hexdigest() != kv["launcher_sha256"]:
        raise RuntimeError("Embedded launcher SHA-256 mismatch")
    return launcher, compat, hashlib.sha256(raw).hexdigest()


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise AssertionError(f"FAIL: {msg}")
    print(f"PASS: {msg}", flush=True)


def ssh_ok(sup: SimSupervisor, cmd: str, stdin_data: bytes | None = None, timeout: float = 60.0) -> str:
    res = run_ssh(
        host=sup.target.default_ssh_host,
        port=sup.ssh_port,
        user=sup.target.default_ssh_user,
        password=sup.target.default_ssh_password,
        command=cmd,
        stdin_data=stdin_data,
        login_shell=True,
        timeout=timeout,
    )
    out = res.stdout.decode("utf-8", errors="replace").replace("\r", "")
    err = res.stderr.decode("utf-8", errors="replace").replace("\r", "")
    if res.returncode != 0:
        raise RuntimeError(f"SSH failed (rc={res.returncode}): {cmd}\nSTDOUT:\n{out}\nSTDERR:\n{err}")
    return out


def ssh_rc(sup: SimSupervisor, cmd: str, timeout: float = 30.0) -> tuple[int, str, str]:
    res = run_ssh(
        host=sup.target.default_ssh_host,
        port=sup.ssh_port,
        user=sup.target.default_ssh_user,
        password=sup.target.default_ssh_password,
        command=cmd,
        login_shell=True,
        timeout=timeout,
    )
    return (
        res.returncode,
        res.stdout.decode("utf-8", errors="replace").replace("\r", ""),
        res.stderr.decode("utf-8", errors="replace").replace("\r", ""),
    )


def ssh_bytes(sup: SimSupervisor, cmd: str, timeout: float = 30.0) -> bytes:
    res = run_ssh(
        host=sup.target.default_ssh_host,
        port=sup.ssh_port,
        user=sup.target.default_ssh_user,
        password=sup.target.default_ssh_password,
        command=cmd,
        login_shell=True,
        timeout=timeout,
    )
    if res.returncode != 0:
        raise RuntimeError(f"SSH bytes failed (rc={res.returncode}): {cmd}\n{res.stderr!r}")
    return res.stdout


def main() -> int:
    target_id = os.environ.get("NBT_SIM_TARGET", "evo")
    cache_root = os.environ.get("NBT_SIM_CACHE") or image_root(target_id)
    save_shots = os.environ.get("NBT_SIM_SAVE_SHOTS", "")
    target = get_target(target_id)
    sup = SimSupervisor(
        target,
        profile="verify-screen",
        cache_root=cache_root,
        ssh_port=2226,
        autostart_ssh=True,
        fresh_overlay=True,
        enable_gpu=True,
        headless_gpu=True,
    )
    sup.start()
    try:
        with tempfile.TemporaryDirectory(prefix="nbt-sim-p2a-") as td:
            shot_dir = save_shots if save_shots else td
            if save_shots:
                os.makedirs(save_shots, exist_ok=True)

            sup.wait_for_boot(min_count=1, timeout=90.0)
            check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user, target.default_ssh_password, timeout=30.0),
                  f"SSH reachable on 127.0.0.1:{sup.ssh_port}")
            assert sup.gpu is not None

            print("\n=== Gate 1: LayerManagerControl Shadow & Standby Surface 256 ===", flush=True)
            scr = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get screen 0")
            check("x=1440, y=540" in scr, f"get screen 0 -> {scr.strip()!r}")
            lay = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get layer 0x80000000")
            check("256(0x100)" in lay, f"get layer 0x80000000 -> {lay.strip()!r}")
            surf = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get surface 256")
            check("visibility:           1" in surf and "native surface:       1" in surf,
                  f"get surface 256 -> {surf.strip()!r}")

            ssh_ok(sup, "/opt/sys/bin/LayerManagerControl dump surface 256 to /tmp/s256.bmp")
            bmp = ssh_bytes(sup, "cat /tmp/s256.bmp")
            expected_bmp = 54 + 1440 * 540 * 4
            check(bmp[:2] == b"BM" and len(bmp) == expected_bmp,
                  f"standby BMP valid ({len(bmp)} bytes)")
            bw, bh, bpp = struct.unpack_from("<iiH", bmp, 18)[0], struct.unpack_from("<iiH", bmp, 22)[0], struct.unpack_from("<H", bmp, 28)[0]
            check(bw == 1440 and bh == 540 and bpp == 32, f"standby BMP dims {bw}x{bh}@{bpp}bpp")
            check(any(b != 0 for b in bmp[54:54 + 4096]), "standby BMP pixels non-blank")

            st = sup.gpu.status()
            check(st.get("host_ready") is True and st.get("order") == [256], f"host GPU status -> {st}")
            standby_png = os.path.join(shot_dir, "screen_standby.png")
            standby_shot = sup.gpu.screenshot(standby_png)
            check(standby_shot.get("ok") and standby_shot.get("non_blank"), f"standby PNG -> {standby_shot}")
            standby_bytes = open(standby_png, "rb").read()
            check(standby_bytes[:8] == b"\x89PNG\r\n\x1a\n", "standby PNG header valid")

            # The LayerManager client iDrive links (libilmClient): layers, their order,
            # the display's order, surface properties, and the display left as found.
            ilm = ssh_ok(sup, "ilm-smoke", timeout=120.0)
            ilm_lines = [line for line in ilm.splitlines() if line.startswith(("PASS", "FAIL"))]
            check("ILM-SMOKE OK" in ilm and len(ilm_lines) >= 20 and not any(line.startswith("FAIL") for line in ilm_lines),
                  f"ilm-smoke: {len(ilm_lines)} LayerManager client checks -> {[line for line in ilm.splitlines() if not line.startswith('PASS')]}")
            lay_after = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get layer 0x80000000")
            st_after = sup.gpu.status()
            check("256(0x100)" in lay_after and st_after.get("order") == [256],
                  f"iDrive's layer and the panel are as before -> {st_after.get('order')}")

            print("\n=== Gate 2: Guest GLES 2.0 Stream (`gl-smoke`) & Host Compositor ===", flush=True)
            ssh_ok(sup, "rm -f /tmp/gl_smoke.log; (gl-smoke --show --hold 15 >/tmp/gl_smoke.log 2>&1 &); sleep 2")
            gl_lay = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get layer 0x80000000")
            s1291_live = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get surface 1291")
            gl_live_log = ssh_ok(sup, "cat /tmp/gl_smoke.log")
            print(f"  live s1291={s1291_live.strip()!r} log={gl_live_log.strip()!r}", flush=True)
            check("1291(0x50b)" in gl_lay, f"surface 1291 on HMI layer while held -> {gl_lay.strip()!r}")
            gl_png = os.path.join(shot_dir, "screen_gl_smoke.png")
            gl_shot = sup.gpu.screenshot(gl_png)
            print(f"  gl-smoke host screenshot: {gl_shot}", flush=True)
            c = gl_shot.get("center", [0, 0, 0, 0])
            cor = gl_shot.get("corner", [0, 0, 0, 0])
            check(c[0] > 200 and 80 < c[1] < 160 and c[2] < 60, f"gl-smoke center orange: {c}")
            check(cor[0] < 40 and cor[1] < 50 and 30 < cor[2] < 90, f"gl-smoke corner navy: {cor}")
            check("unfinished frame of 255,0,0 is drawn" in gl_live_log,
                  "the red frame gl-smoke drew after it and did not finish is not on the screen")

            # Wait for gl-smoke to exit and unbind 1291 cleanly (the hold leaves room for
            # slow SSH sessions on a busy host: the picture above must be taken inside it)
            deadline = time.monotonic() + 40.0
            while time.monotonic() < deadline and "native surface:       4294967295" not in ssh_ok(
                    sup, "/opt/sys/bin/LayerManagerControl get surface 1291"):
                time.sleep(1.0)
            gl_out = ssh_ok(sup, "cat /tmp/gl_smoke.log")
            check("GL_SMOKE: PASS" in gl_out, f"gl-smoke guest output: {gl_out.strip()!r}")
            s1291 = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get surface 1291")
            check("native surface:       4294967295" in s1291, f"surface 1291 unbound after exit -> {s1291.strip()!r}")
            # Restore standby 256 for clean Gate 3 baseline
            ssh_ok(sup, "/opt/sys/bin/LayerManagerControl set layer 0x80000000 render order 0x100 && /opt/sys/bin/LayerManagerControl set surface 256 visibility 1")

            print("\n=== Gate 3: Real ARMv7 NBT Manager LVGL UI on Surface 1290 ===", flush=True)
            release = evo_release()
            print(f"  release: {release}", flush=True)
            launcher_bytes, compat, rel_sha = extract_release_info(release)
            key_bytes = open(manager_public_key(), "rb").read()
            rel_bytes = open(release, "rb").read()
            staging = f"/tmp/nbt-manager-{secrets.token_hex(12)}"
            ssh_ok(sup, "mount -uw /net/hu-omap/fs/sda0 && echo OK")
            ssh_ok(sup, f"umask 077; mkdir {staging} && cat > {staging}/launcher && chmod 700 {staging}/launcher",
                   stdin_data=launcher_bytes)
            out_inst = ssh_ok(
                sup,
                f"{staging}/launcher --bootstrap-manager {len(key_bytes)} {len(rel_bytes)} {compat} {rel_sha}",
                stdin_data=key_bytes + rel_bytes,
                timeout=120.0,
            )
            check("INSTALLED" in out_inst, f"Manager installed: {out_inst.strip()!r}")
            ref_rc, ref_out, ref_err = ssh_rc(sup, f"{staging}/launcher --refresh-setup", timeout=120.0)
            check(ref_rc == 0 and "REFRESHED" in ref_out,
                  f"Manager --refresh-setup: rc={ref_rc} out={ref_out.strip()!r} err={ref_err.strip()!r}")
            ssh_ok(sup, f"rm -rf {staging} && mount -ur /net/hu-omap/fs/sda0 && echo OK")

            # Launch real Manager UI in background, wait for gui-live, then send the
            # real plugin hold signal ("1 show\n" -> /dev/shmem/nbt-manager-hmi).
            # The manager's debug log is on while this file exists.
            ssh_ok(sup, "umask 077; : > /var/opt/nbt-manager/manager/debug.log; echo OK")
            ssh_ok(sup, "rm -f /tmp/mgr.log /dev/shmem/nbt-manager-hmi; (/var/opt/nbt-manager/manager/nbt-manager-launcher --open >/tmp/mgr.log 2>&1 &); echo LAUNCHED")
            # Until the launcher calls the GUI ready: under emulation a first start can pass
            # the launcher's 5 s limit, and it starts the GUI again (a show signal sent to
            # the first one would be lost).
            live_ready = False
            for _ in range(90):
                rc_live, mgr_debug, _ = ssh_rc(sup, "cat /var/opt/nbt-manager/manager/debug.log; test -e /dev/shmem/nbt-manager-gui-live")
                if rc_live == 0 and "GUI ready after" in mgr_debug:
                    live_ready = True
                    break
                time.sleep(1.0)
            if "not ready within" in mgr_debug:
                print("  (the launcher restarted the GUI once: first start slower than its limit)", flush=True)
            check(live_ready, "Real Manager gui created /dev/shmem/nbt-manager-gui-live")
            ssh_ok(sup, "umask 077; cat > /dev/shmem/nbt-manager-hmi && chmod 600 /dev/shmem/nbt-manager-hmi",
                   stdin_data=b"1 show\n")
            mgr_shown = False
            mgr_lay = ""
            for _ in range(40):
                mgr_lay = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get layer 0x80000000")
                if "1290(0x50a)" in mgr_lay:
                    mgr_shown = True
                    break
                time.sleep(0.5)
            if not mgr_shown:
                mgr_log = ssh_rc(sup, "cat /tmp/mgr.log /var/opt/nbt-manager/manager/debug.log; echo ---SIM---; cat /dev/shmem/sim-screen.log /dev/shmem/sim-most.log; echo ---SHMEM---; ls -la /dev/shmem; cat /dev/shmem/nbt-manager-hmi 2>/dev/null")[1]
                print(f"DEBUG mgr diagnostics:\n{mgr_log}", flush=True)
            check(mgr_shown, f"Real Manager surface 1290(0x50a) on HMI layer -> {mgr_lay.strip()!r}")

            # No capture shim in iDrive here: the Manager says so in a notice once it is shown. Wait for
            # it, so the picture below is the settled one and the controller checks start from the notice.
            for _ in range(40):
                if "capture: controller keys" in ssh_rc(sup, "cat /var/opt/nbt-manager/manager/debug.log")[1]:
                    break
                time.sleep(0.5)
            time.sleep(1.5)  # allow LVGL frame & animation to settle
            mgr_png = os.path.join(shot_dir, "screen_manager.png")
            mgr_shot = sup.gpu.screenshot(mgr_png)
            mgr_bytes = open(mgr_png, "rb").read()
            print(f"  Manager host screenshot: {mgr_shot} ({len(mgr_bytes)} bytes)", flush=True)
            check(mgr_shot.get("ok") and mgr_shot.get("non_blank"), "Manager screenshot non-blank")
            check(mgr_bytes[:8] == b"\x89PNG\r\n\x1a\n" and mgr_bytes != standby_bytes,
                  "Manager screenshot distinct from standby surface 256")

            # The controller, through the MOST service's stand-in: the manager is its client.
            most = ssh_ok(sup, "sim-most ctl status")
            if '"NBTMGR_INPUT"' not in most:
                diag = ssh_rc(sup, "cat /dev/shmem/sim-most.log; echo ---MGR---; cat /tmp/mgr.log /var/opt/nbt-manager/manager/debug.log")[1]
                print(f"DEBUG most diagnostics:\n{diag}", flush=True)
            check('"NBTMGR_INPUT"' in most and "E503" in most,
                  f"Manager is a client of sim-most and controls the controller's FBlock: {most.strip().splitlines()[1:4]}")
            def settled(name: str, before: bytes | None = None) -> bytes:
                """The panel once two pictures in a row are equal (and differ from `before`), 10 s at most."""
                path = os.path.join(shot_dir, name)
                now = b""
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    time.sleep(0.5)
                    sup.gpu.screenshot(path)
                    last, now = now, open(path, "rb").read()
                    if now == last and now != before:
                        break
                return now

            def knob_diag() -> None:
                diag = ssh_rc(sup, "sim-most ctl status; cat /dev/shmem/sim-most.log; echo ---MGR---; cat /var/opt/nbt-manager/manager/debug.log")[1]
                print(f"DEBUG knob diagnostics:\n{diag}", flush=True)

            def gui_inputs(kind: str) -> int:
                log = ssh_rc(sup, "cat /var/opt/nbt-manager/manager/debug.log")[1]
                return sum(1 for line in log.splitlines() if line.rstrip().endswith(f"input {kind}"))

            # A press closes the notice: the picture changes. The list behind it has one row, so the
            # turns are read in the Manager's log. The first turn report gives the knob's position,
            # each later one a step.
            base = settled("screen_manager_notice.png")
            ssh_ok(sup, "sim-most ctl push")
            closed = settled("screen_manager_pushed.png", base)
            if closed == base:
                knob_diag()
            check(closed != base and gui_inputs("select") >= 1,
                  "the Manager's screen answers the controller's press (sim-most ctl push)")

            def screen_log(change: str) -> bool:
                """The Manager logged a screen change ("screen apps -> settings-sections"), 10 s at most."""
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    if change in ssh_rc(sup, "cat /var/opt/nbt-manager/manager/debug.log")[1]:
                        return True
                    time.sleep(0.5)
                return False

            # The header's gear has the focus once the notice is closed: a press opens
            # Settings, BACK gives the applications back.
            ssh_ok(sup, "sim-most ctl push")
            opened = screen_log("-> settings")
            settings_shot = settled("screen_manager_settings.png", closed)
            if not opened:
                knob_diag()
            check(opened and settings_shot != closed, "a press on the gear opens Settings (screen -> settings)")
            ssh_ok(sup, "sim-most ctl key back")
            back = screen_log("screen settings")
            back_shot = settled("screen_manager_back.png", settings_shot)
            if not back:
                knob_diag()
            check(back and back_shot != settings_shot, "and BACK closes it (sim-most ctl key back)")
            downs = gui_inputs("down")
            ssh_ok(sup, "sim-most ctl turn 1 && sim-most ctl turn 1 && sim-most ctl turn 1")
            steps = 0
            for _ in range(20):
                steps = gui_inputs("down") - downs
                if steps >= 2:
                    break
                time.sleep(0.5)
            if steps < 2:
                knob_diag()
            check(steps >= 2, f"and reads its turns as steps down: {steps} (sim-most ctl turn)")

            # Send real iDrive aside signal so Manager restores standby 256 and exits cleanly.
            ssh_ok(sup, "umask 077; cat > /dev/shmem/nbt-manager-hmi && chmod 600 /dev/shmem/nbt-manager-hmi",
                   stdin_data=b"2 aside\n")
            restored = False
            post_lay = ""
            for _ in range(20):
                post_lay = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get layer 0x80000000")
                if "256(0x100)" in post_lay and "1290" not in post_lay:
                    restored = True
                    break
                time.sleep(0.5)
            ssh_rc(sup, "slay -s TERM nbt-manager-launcher nbt-manager-gui 2>/dev/null; rm -f /dev/shmem/nbt-manager-hmi; true")
            time.sleep(0.5)
            s1290_post = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get surface 1290")
            check(restored and "native surface:       4294967295" in s1290_post,
                  f"Manager restored 256(0x100) and unbound 1290 -> layer={post_lay.strip()!r}, s1290={s1290_post.strip()!r}")

            print("\n=== Gate 4: Real nbt-runner Dynamic Linkage Check ===", flush=True)
            ssh_ok(sup, "test -f /opt/hmi/otf/libBMWOTFapi.so.3 && echo OTF_OK")
            rc_run, out_run, err_run = ssh_rc(
                sup,
                "DL_DEBUG=libs /var/opt/nbt-manager/manager/slots/0/runner 2>&1; echo EXIT_RC=$?",
                timeout=20.0,
            )
            combined = out_run + err_run
            has_missing = (
                "Could not find library" in combined
                or "cannot open shared object" in combined
                or "unknown symbol" in combined
                or "unresolved" in combined.lower()
            )
            loaded_ok = (
                "object libscreen.so.1 loaded" in combined
                and "object libEGL.so.1 loaded" in combined
                and "object libGLESv2.so.1 loaded" in combined
                and "[nbt-runner] no application payload" in combined
            )
            check(not has_missing and loaded_ok,
                  f"nbt-runner loaded libscreen/libEGL/libGLESv2 cleanly with zero missing libs/symbols (rc={rc_run})")

            print("\n=== Gate 5: QMP Snapshot Round-Trip With GPU Daemon Live ===", flush=True)
            save_ms = sup.snapshots().save("screen-clean")
            print(f"  savevm screen-clean: {save_ms:.1f} ms", flush=True)
            load_ms = sup.snapshots().load("screen-clean")
            print(f"  loadvm screen-clean: {load_ms:.1f} ms", flush=True)
            check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user, target.default_ssh_password, timeout=15.0),
                  "SSH live after loadvm")
            st_post = sup.gpu.status()
            check(st_post.get("host_ready") is True, f"GPU daemon still live after loadvm -> {st_post}")
            gl_post = ssh_ok(sup, "gl-smoke --show")
            check("GL_SMOKE: PASS" in gl_post, f"gl-smoke passed again after loadvm: {gl_post.strip()!r}")

            print("\nALL SCREEN GATES PASSED!", flush=True)
    finally:
        sup.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
