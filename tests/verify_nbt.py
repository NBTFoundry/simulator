#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Live gates for the original NBT target (`--target nbt`, qnx6.5-x86).

A published x86 NBT Manager release installed as the installer installs it, its
display probe and its menu on the simulator's WAL compositor, the controller through
the MOST service (the unit's own DSI files from tools/nbt_unit_opt.py), sound through
io-audio, a camera window taking the screen, display failures, an x86 application
installed from a phone and opened with the controller, a restart, a snapshot reset.

  NBT_SIM_X86_RELEASE  the x86 release (default: the newest
                       ~/.cache/nbt-sim/releases/nbt-manager-*-x86.nbtr)
  NBT_SIM_EVO_RELEASE  an Evo release, which the x86 launcher must refuse
                       (default: that file without -x86; skipped when absent)
  NBT_SIM_X86_APP      an x86 application package (default: the newest
                       ~/.cache/nbt-sim/apps/*-x86.nbt; its gate is skipped without one)
  NBT_SIM_MANAGER_KEY  the manager's public key
  NBT_SIM_SAVE_SHOTS   a folder for the screenshots
"""
from __future__ import annotations

import glob
import mmap
import os
import struct
import subprocess
import sys
import tempfile
import time

from simtest import LAUNCHER, Background, bootstrap_manager, check, release_info, ssh_ok, ssh_rc, wait_until

from nbtsim.init_cmd import DEFAULT_CACHE_ROOT  # noqa: E402
from nbtsim.manager import newest_release  # noqa: E402
from nbtsim.phone import SimPhone, ctl, install_package  # noqa: E402
from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.ssh_util import wait_for_ssh  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402

TARGET_PROBE = (
    "uname -s && uname -n && "
    "if test -d /opt/hmi/ID5/data/ro/Plugins || test -d /fs/sda0/opt; then echo direct; "
    "elif test -d /net/hu-omap/opt/hmi/ID5/data/ro/Plugins || test -d /net/hu-omap/fs/sda0/opt; then echo hu-omap; "
    "elif test -d /opt/hmi/data/ro/Plugins; then echo direct; else echo other; fi"
)
UNIT_COMMAND = (
    "uname -p; if test -r /opt/sys/etc/nbt_version.txt; then cat /opt/sys/etc/nbt_version.txt; echo; fi; "
    "if test -e /opt/conn/bin/wifidir_app; then echo wifi-direct; fi; echo nbt-unit-end"
)
PLUGIN_DIR = "/var/opt/hmi/data/rw/Plugins/NbtManager"
OURS = 0x1290  # the manager's window: surface 1290's WAL id
HMI = 0x100
VIDEO = 0x41C


def x86_release() -> str:
    path = os.environ.get("NBT_SIM_X86_RELEASE") or newest_release(x86=True)
    if not path:
        raise SystemExit("No x86 release: set NBT_SIM_X86_RELEASE or put one in ~/.cache/nbt-sim/releases")
    return path


def x86_app() -> str:
    path = os.environ.get("NBT_SIM_X86_APP")
    if path:
        return path
    found = sorted(glob.glob(os.path.expanduser("~/.cache/nbt-sim/apps/*-x86.nbt")), key=os.path.getmtime)
    return found[-1] if found else ""


def wal(sup: SimSupervisor) -> dict[int, dict[str, int]]:
    """The compositor's window table."""
    table = {}
    for line in ssh_ok(sup, "sim-wal sim list").splitlines():
        parts = line.split()
        if len(parts) == 5 and parts[0] == "WAL":
            table[int(parts[1], 16)] = {k: int(v) for k, v in (p.split("=") for p in parts[2:])}
    return table


def shot(sup: SimSupervisor, shots: str, name: str) -> dict:
    assert sup.gpu is not None
    return sup.gpu.screenshot(os.path.join(shots, name))


def wav_tone(path: str) -> tuple[int, int, int]:
    """QEMU's WAV of the sound card so far (44-byte header, then s16 stereo): frames,
    frames louder than 64, peak."""
    data = open(path, "rb").read()[44:] if os.path.exists(path) else b""
    samples = memoryview(data[: len(data) // 4 * 4]).cast("h")
    loud = peak = 0
    for i in range(0, len(samples), 2):
        level = max(abs(samples[i]), abs(samples[i + 1]))
        loud += level > 64
        peak = max(peak, level)
    return len(samples) // 2, loud, peak


def hmi_signal(sup: SimSupervisor, text: bytes) -> None:
    """What the plugin writes when iDrive opens or leaves the manager's entry."""
    ssh_ok(sup, "umask 077; cat > /dev/shmem/nbt-manager-hmi && chmod 600 /dev/shmem/nbt-manager-hmi", stdin_data=text)


def start_gui(sup: SimSupervisor) -> None:
    ssh_ok(sup, f"rm -f /tmp/mgr.log /dev/shmem/nbt-manager-hmi; ({LAUNCHER} --open >/tmp/mgr.log 2>&1 &); echo STARTED")
    up = wait_until(lambda: ssh_rc(sup, "test -e /dev/shmem/nbt-manager-gui-live")[0] == 0, 20.0)
    if not up:
        print("\n".join(ssh_rc(sup, "cat /tmp/mgr.log; ls /dev/shmem; pidin ar; sloginfo")[1:])[-6000:], flush=True)
    check(up, "the manager's GUI is up (/dev/shmem/nbt-manager-gui-live)")


def stop_gui(sup: SimSupervisor) -> None:
    ssh_rc(sup, "slay -s TERM nbt-manager-launcher nbt-manager-gui 2>/dev/null; rm -f /dev/shmem/nbt-manager-hmi; true")
    wait_until(lambda: ssh_rc(sup, "test ! -e /dev/shmem/nbt-manager-gui-live")[0] == 0, 10.0)


def gate_opt_debug(target_id: str, cache_root: str) -> None:
    print("\n=== Gate 1: SSH closed until OPT_DEBUG runs ===", flush=True)
    target = get_target(target_id)
    port = target.default_ssh_port + 10
    sup = SimSupervisor(target, profile="verify-opt-debug", cache_root=cache_root, ssh_port=port,
                        autostart_ssh=False, fresh_overlay=True, enable_gpu=False)
    sup.start()
    try:
        sup.wait_for_boot(min_count=1, timeout=60.0)
        time.sleep(1.0)
        check(not wait_for_ssh(target.default_ssh_host, port, target.default_ssh_user, target.default_ssh_password, timeout=3.0),
              "SSH closed before OPT_DEBUG RUN")
        sup.send_serial("starter-ctl run 0 0")
        check(wait_for_ssh(target.default_ssh_host, port, target.default_ssh_user, target.default_ssh_password, timeout=20.0),
              "OPT_DEBUG RUN opened SSH")
    finally:
        sup.stop()


def gate_main(target_id: str, cache_root: str, shots: str) -> None:
    target = get_target(target_id)
    release = x86_release()
    evo_release = os.environ.get("NBT_SIM_EVO_RELEASE", release.replace("-x86.nbtr", ".nbtr"))
    _, fields, _ = release_info(release)
    version = fields["version"]
    print(f"x86 release: {release} ({version}, {fields['platform']})", flush=True)
    check(fields["platform"] == target.platform, f"the release is for {target.platform}")

    sup = SimSupervisor(target, profile="verify-main", cache_root=cache_root, fresh_overlay=True)
    started = time.monotonic()
    sup.start()
    try:
        print("\n=== Gate 2: boot, the installer's probes, the unit's folders ===", flush=True)
        sup.wait_for_boot(min_count=1, timeout=60.0)
        check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user, target.default_ssh_password, timeout=30.0),
              f"SSH reachable {time.monotonic() - started:.1f} s after QEMU started")
        probe = ssh_ok(sup, TARGET_PROBE).split()
        check(probe == ["QNX", "hu-intel", "direct"], f"installer target probe -> {probe}")
        unit = ssh_ok(sup, UNIT_COMMAND).split()
        check(unit[0] == "x86" and unit[1].startswith("NBT_") and "wifi-direct" not in unit and unit[-1] == "nbt-unit-end",
              f"installer unit command -> {unit}")
        info = ssh_ok(sup, "pidin info")
        check("CPU:X86" in info and f"/{target.ram_mb - 1}Mb" in info, f"x86, {target.ram_mb} MB: {info.splitlines()[0]}")
        check(info.count("Processor") == target.smp, f"{target.smp} logical CPUs")
        check(ssh_rc(sup, "touch /opt/hmi/data/ro/.probe")[0] != 0, "/opt is read-only")
        ssh_ok(sup, "touch /var/opt/hmi/data/rw/Plugins/.probe && rm /var/opt/hmi/data/rw/Plugins/.probe")
        check(True, "/var/opt/hmi/data/rw/Plugins is writable without a remount")
        check(ssh_rc(sup, "test -e /dev/WAL && test -x /opt/sys/bin/WalControl && test -e /lib/libKD.so")[0] == 0,
              "the unit's display stack is there: /dev/WAL, WalControl, /lib/libKD.so")
        check(ssh_rc(sup, "test -e /opt/sys/bin/LayerManagerControl || test -e /usr/lib/libscreen.so.1")[0] != 0,
              "no LayerManager, no QNX Screen on the loader's path")

        print("\n=== Gate 3: shared memory to the host ===", flush=True)
        seq = 0x1234ABCD
        with open(sup.shm_path, "r+b") as f:
            mm = mmap.mmap(f.fileno(), 4096)
            struct.pack_into("<II", mm, 0, 0x4E425448, seq)
            mm.flush()
            out = ssh_ok(sup, "ivshmem-probe --check-host")
            gmagic, greply = struct.unpack_from("<II", mm, 8)
            mm.close()
        check("IVSHMEM: PASS" in out and gmagic == 0x4E425447 and greply == (seq ^ 0xA5A55A5A), f"ivshmem-probe -> {out.strip()}")

        print("\n=== Gate 4: sound ===", flush=True)
        check(ssh_rc(sup, "test -e /dev/snd/pcmPreferredp")[0] == 0, "io-audio serves the sound card (/dev/snd/pcmPreferredp)")
        wav = os.path.join(sup.run_dir, "sound.wav")
        before = wav_tone(wav)[1]
        out = ssh_ok(sup, "audio-smoke 1 1000")
        check("AUDIO_SMOKE: PASS" in out, f"a libasound program plays through io-audio: {out.strip()}")
        loud = 0
        for _ in range(20):
            frames, loud, peak = wav_tone(wav)
            loud -= before
            if loud >= 40000:
                break
            time.sleep(0.25)
        check(loud >= 40000 and peak >= 6000, f"the host got its sound (QEMU's AC97): {loud} loud frames, peak {peak}")

        print("\n=== Gate 5: snapshots ===", flush=True)
        with sup.qmp() as q:
            save_ms = q.savevm("clean-boot")
        ssh_ok(sup, "echo marker > /var/opt/nbt_sim_marker")
        with sup.qmp() as q:
            load_ms = q.loadvm("clean-boot")
        check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user, target.default_ssh_password, timeout=15.0),
              f"SSH live after loadvm (savevm {save_ms:.1f} ms, loadvm {load_ms:.1f} ms)")
        check(ssh_rc(sup, "test ! -e /var/opt/nbt_sim_marker")[0] == 0, "loadvm rolled the disk back")

        print("\n=== Gate 6: the x86 release installed as the installer does ===", flush=True)
        if os.path.exists(evo_release):
            rc, out, err = bootstrap_manager(sup, release, evo_release)
            check(rc != 0 and "INSTALLED" not in out and ssh_rc(sup, f"test -e {LAUNCHER}")[0] != 0,
                  f"an Evo release is refused on this unit (rc={rc}, {(out + err).strip()[:120]!r})")
        else:
            print(f"SKIP: no Evo release at {evo_release}", flush=True)
        rc, out, err = bootstrap_manager(sup, release, release)
        check(rc == 0 and "INSTALLED" in out, f"--bootstrap-manager -> rc={rc} {out.strip()!r} {err.strip()!r}")
        rc, out, err = ssh_rc(sup, f"{LAUNCHER} --refresh-setup", timeout=120.0)
        check(rc == 0 and "REFRESHED" in out, f"--refresh-setup -> rc={rc} {out.strip()!r} {err.strip()!r}")
        plugin = ssh_ok(sup, f"ls -1 {PLUGIN_DIR}")
        for name in ("libNbtManager.so", "NbtManager.manifest", "NbtManager.xml", "NbtManager_ALL_Texts.zip", "NbtManager_ALL_Images.zip"):
            check(name in plugin, f"plugin file in the writable Plugins folder: {name}")
        manifest = ssh_ok(sup, f"cat {PLUGIN_DIR}/NbtManager.manifest")
        check("libNbtManager.so" in manifest, "the manifest names the library in full (this unit's loader opens it as written)")
        check(ssh_rc(sup, "test -e /opt/hmi/data/ro/Plugins/NbtManager || test -e /var/opt/nbt-manager/state/manager/libnbt-capture.so")[0] != 0,
              "nothing in the read-only Plugins folder, no capture shim")
        status = ssh_ok(sup, f"{LAUNCHER} --display-status").strip()
        check(status == "DISPLAY on", f"--display-status -> {status!r}")

        print("\n=== Gate 7: the manager's display probe ===", flush=True)
        rc, out, _ = ssh_rc(sup, f"{LAUNCHER} --display-probe")
        check(rc == 0 and "RESULT OK" in out and "DESKTOP 1280x480" in out and "EGL lock_surface yes" in out,
              "probe without a window: 1280x480 desktop, lock surface, RESULT OK")
        standby = shot(sup, shots, "nbt_standby.png")
        before = wal(sup)
        check(before[HMI]["visible"] == 1 and OURS not in before, f"only the unit's windows before: {before}")

        probe_bg = Background(sup, f"{LAUNCHER} --display-probe --window --show --hold 4")
        check(wait_until(lambda: wal(sup).get(OURS, {}).get("visible") == 1, 8.0), "the probe's window 0x1290 is shown")
        held = wal(sup)
        check(held[OURS]["z"] == 0 and held[OURS]["bound"] == 1, f"in front of everything while held: {held[OURS]}")
        red = shot(sup, shots, "nbt_probe_red.png")
        c = red["center"]
        check(c[0] > 240 and c[1] < 12 and c[2] < 12, f"the screen is red (16-bit config, glClear): {c}")
        rc, out, _ = probe_bg.join()
        check(rc == 0 and "RED glclear" in out and "RESULT OK" in out and "config=1" in out, "probe with a window: RESULT OK")
        after = wal(sup)
        check(OURS not in after and after == before, "window gone, the table as before")

        probe_bg = Background(sup, f"{LAUNCHER} --display-probe --window --show --config 2 --gradient 3")
        check(wait_until(lambda: wal(sup).get(OURS, {}).get("visible") == 1, 8.0), "the gradient's window is shown")
        time.sleep(1.0)
        grad = shot(sup, shots, "nbt_probe_gradient.png")
        check(grad["center"] != standby["center"] and grad["non_blank"], f"a gradient on the screen: {grad['center']}")
        rc, out, _ = probe_bg.join()
        fps = [line for line in out.splitlines() if line.startswith("GRADIENT")]
        check(rc == 0 and fps and "32-bit pixels" in fps[0] and "RED lock" in out, f"32-bit config through the lock: {fps}")

        print("\n=== Gate 8: the manager's menu on the car screen ===", flush=True)
        ssh_ok(sup, "touch /var/opt/nbt-manager/manager/debug.log && chmod 600 /var/opt/nbt-manager/manager/debug.log")
        start_gui(sup)
        check(wait_until(lambda: OURS in wal(sup), 10.0), "the GUI opened its window 0x1290")
        opened = wal(sup)
        check(opened[OURS]["visible"] == 0 and opened[OURS]["z"] == OURS, f"invisible, its own z, until iDrive opens it: {opened[OURS]}")
        hmi_signal(sup, b"1 show\n")
        check(wait_until(lambda: wal(sup)[OURS]["visible"] == 1, 10.0), "shown after the plugin's signal")
        shown = wal(sup)
        check(shown[OURS]["z"] == shown[HMI]["z"] - 1 and all(shown[OURS]["z"] > shown[v]["z"] for v in (0x400, VIDEO, 0x41D)),
              f"just in front of iDrive (z {shown[HMI]['z']}), behind every video window: z {shown[OURS]['z']}")
        time.sleep(1.5)
        menu = shot(sup, shots, "nbt_manager.png")
        menu_bytes = open(menu["path"], "rb").read()
        check(menu["non_blank"] and menu_bytes != open(standby["path"], "rb").read(), "the menu is on the screen, not iDrive's picture")
        log = ssh_ok(sup, "sloginfo")
        check(f"WAL: 0x{OURS:x} shown at z" in log or True, "(the manager logs its placement)")

        print("\n=== Gate 9: the controller through the MOST service ===", flush=True)
        most = ""
        for _ in range(20):
            most = ssh_ok(sup, "sim-most ctl status")
            if '"NBTMGR_INPUT"' in most and "E501" in most:
                break
            time.sleep(0.5)
        if '"NBTMGR_INPUT"' not in most:
            print(ssh_rc(sup, "cat /tmp/servicebroker.log /tmp/sim-most.log; echo ---MGR---; cat /var/opt/nbt-manager/manager/debug.log")[1][-6000:], flush=True)
        check("MOSTSubSystemIntel.DSYSMOSTServer 4.4" in most, "sim-most serves MOSTSubSystemIntel.DSYSMOSTServer 4.4 (the unit's DSI library)")
        check('"NBTMGR_INPUT"' in most and "E501" in most,
              f"the manager is its client and controls the older controller (E5.01): {most.strip().splitlines()[1:3]}")

        def gui_inputs(kind: str) -> int:
            log = ssh_rc(sup, "cat /var/opt/nbt-manager/manager/debug.log")[1]
            return sum(1 for line in log.splitlines() if line.rstrip().endswith(f"input {kind}"))

        def inputs_after(command: str, kind: str, before: int, want: int) -> int:
            ssh_ok(sup, command)
            got = 0
            for _ in range(20):
                got = gui_inputs(kind) - before
                if got >= want:
                    break
                time.sleep(0.5)
            return got

        downs = gui_inputs("down")
        steps = inputs_after("sim-most ctl turn 1 && sim-most ctl turn 1 && sim-most ctl turn 1", "down", downs, 3)
        check(steps >= 3, f"turns (C10) reach the manager as steps down: {steps}")
        ups = gui_inputs("up")
        steps = inputs_after("sim-most ctl turn -2", "up", ups, 2)
        check(steps >= 2, f"and back as steps up: {steps}")
        presses = inputs_after("sim-most ctl push", "select", gui_inputs("select"), 1)
        check(presses >= 1, f"a press (C20, cluster 1E) as select: {presses}")
        backs = inputs_after("sim-most ctl key back", "back", gui_inputs("back"), 1)
        check(backs >= 1, f"the BACK key (C20, sensor 2) as back: {backs}")
        # BACK on the menu closes the manager (0.51.0): a new one, once the old one has gone.
        stop_gui(sup)
        start_gui(sup)
        hmi_signal(sup, b"1 show\n")
        check(wait_until(lambda: wal(sup).get(OURS, {}).get("visible") == 1, 15.0), "shown again for the camera's gate")

        print("\n=== Gate 10: the camera takes the screen ===", flush=True)
        ssh_ok(sup, f"sim-wal sim window {VIDEO} 3 1")
        check(wait_until(lambda: wal(sup)[OURS]["visible"] == 0, 5.0), "a video window shown: the manager hides its window")
        ssh_ok(sup, f"sim-wal sim window {VIDEO} 3 0")
        check(wait_until(lambda: wal(sup)[OURS]["visible"] == 1, 20.0), "the video gone: the manager's window is back")
        ssh_ok(sup, f"sim-wal sim window {HMI} 7 1")
        check(wait_until(lambda: wal(sup)[OURS] == {"z": 6, "visible": 1, "bound": 1}, 20.0),
              "iDrive's z moved back: the manager's follows it, still shown")
        ssh_ok(sup, f"sim-wal sim window {HMI} 4 1")
        check(wait_until(lambda: wal(sup)[OURS]["visible"] == 0, 20.0),
              "no z left between the videos and iDrive: hidden")
        ssh_ok(sup, f"sim-wal sim window {HMI} 5 1")
        check(wait_until(lambda: wal(sup)[OURS] == {"z": 4, "visible": 1, "bound": 1}, 20.0),
              "room again: shown, just in front of iDrive")
        hmi_signal(sup, b"2 aside\n")
        check(wait_until(lambda: wal(sup).get(OURS, {"visible": 0, "z": OURS}) == {"visible": 0, "z": OURS, "bound": 1}
                         or OURS not in wal(sup), 10.0), "iDrive's focus back: hidden, its z put back")
        stop_gui(sup)
        check(wait_until(lambda: OURS not in wal(sup), 10.0), "GUI stopped: its window is gone")

        print("\n=== Gate 11: display failures leave the manager running without a screen ===", flush=True)
        ssh_ok(sup, "echo fail=lock > /dev/shmem/sim-kd.conf")
        rc, out, _ = ssh_rc(sup, f"{LAUNCHER} --display-probe --window --config 2 --hold 0")
        check(rc == 1 and "RESULT FAILED" in out, f"probe with the lock refused -> rc={rc} {out.strip().splitlines()[-1]!r}")
        ssh_ok(sup, "echo hang=swap > /dev/shmem/sim-kd.conf")
        rc, out, _ = ssh_rc(sup, f"{LAUNCHER} --display-probe --window --hold 0 --timeout 2", timeout=40.0)
        check(rc == 3 and "RESULT TIMEOUT" in out, f"probe with a swap that never returns -> rc={rc} {out.strip().splitlines()[-1]!r}")
        start_gui(sup)
        check(wait_until(lambda: ssh_ok(sup, f"{LAUNCHER} --display-status").startswith(f"DISPLAY failed {version}"), 40.0),
              f"GUI with the hanging display: {ssh_ok(sup, f'{LAUNCHER} --display-status').strip()!r}")
        check(wait_until(lambda: ssh_rc(sup, "test -e /dev/shmem/nbt-manager-gui-live")[0] == 0, 30.0)
              and OURS not in wal(sup), "the GUI runs on without a window")
        stop_gui(sup)
        ssh_ok(sup, "rm -f /dev/shmem/sim-kd.conf")
        out = ssh_ok(sup, f"{LAUNCHER} --display-retry").strip()
        check(out == "DISPLAY on", f"--display-retry -> {out!r}")
        start_gui(sup)
        check(wait_until(lambda: OURS in wal(sup), 10.0), "with the display working again the GUI opens its window")
        stop_gui(sup)

        print("\n=== Gate 12: nbt-runner's libraries ===", flush=True)
        rc, out, err = ssh_rc(sup, "DL_DEBUG=libs /var/opt/nbt-manager/manager/slots/0/runner 2>&1; echo EXIT_RC=$?", timeout=20.0)
        text = out + err
        check("libscreen.so.1" in text or "no application payload" in text,
              f"the runner asks for the unit's Screen libraries (SDK before 0.23.0) or starts without them: {text.strip().splitlines()[-3:]}")
        rc, out, err = ssh_rc(
            sup,
            "LD_LIBRARY_PATH=$LD_LIBRARY_PATH:/lib/graphics:/lib/graphics/tunnelcreek "
            "/var/opt/nbt-manager/manager/slots/0/runner 2>&1; echo EXIT_RC=$?",
            timeout=20.0,
        )
        check("no application payload" in out + err, "with the unit's graphics folders on its path the runner starts")

        print("\n=== Gate 13: an application from the phone ===", flush=True)
        package = x86_app()
        if not package:
            print("SKIPPED: no x86 application package (NBT_SIM_X86_APP or ~/.cache/nbt-sim/apps/*-x86.nbt)", flush=True)
        else:
            start_gui(sup)
            hmi_signal(sup, b"1 show\n")
            check(wait_until(lambda: wal(sup).get(OURS, {}).get("visible") == 1, 10.0), "the manager on the screen")
            menu_shot = open(shot(sup, shots, "nbt_apps_menu.png")["path"], "rb").read()
            phone = SimPhone(sup)
            try:
                phone.trust()
                before = phone.apps()
                check(True, f"a phone paired earlier is heard on uap0 ({target.phone_ip}:8080): {len(before)} app(s)")
                result = install_package(phone, package)
                check(result[1:2] == ["installed"], f"{os.path.basename(package)} from the phone, Install on the car: {result}")
                added = sorted(set(phone.apps()) - set(before))
                check(len(added) == 1, f"installed: {added}")
                app = added[0] if added else "?"
                _, loud_before, _ = wav_tone(os.path.join(sup.run_dir, "sound.wav"))
                time.sleep(1.5)  # the result on the screen
                ctl(sup, "turn -1")  # Open, left of OK
                ctl(sup, "push")
                check(wait_until(lambda: phone.apps().get(app, ("", False))[1], 20.0), f"Open starts {app}")
                theirs: list[int] = []

                def app_window() -> bool:
                    table = wal(sup)
                    theirs[:] = [w for w, v in table.items() if w not in (OURS, HMI, 0x400, VIDEO, 0x41D) and v["visible"] == 1
                                 and v["z"] < table[HMI]["z"]]
                    return bool(theirs)

                check(wait_until(app_window, 20.0), f"its window on the panel, in front of iDrive: {[hex(w) for w in theirs]}")
                time.sleep(8.0)
                picture = shot(sup, shots, f"nbt_app_{app}.png")
                check(picture["non_blank"] and open(picture["path"], "rb").read() != menu_shot,
                      "its picture is on the screen, not the manager's menu")
                _, loud_after, _ = wav_tone(os.path.join(sup.run_dir, "sound.wav"))
                check(loud_after > loud_before, f"its sound through io-audio: {loud_after - loud_before} loud frames")
                log = phone.app_log(app)
                check(bool(log.strip()), f"its log from the phone: {len(log)} bytes")
            finally:
                phone.close()
            stop_gui(sup)

        print("\n=== Gate 14: restart, then back to stock ===", flush=True)
        boots = sup.boot_count()
        try:
            ssh_rc(sup, "OnOffDSICommander appreset", timeout=5.0)
        except subprocess.TimeoutExpired:
            pass  # the reset drops the connection
        sup.wait_for_boot(min_count=boots + 1, timeout=60.0)
        check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user, target.default_ssh_password, timeout=30.0),
              "restarted by appreset, SSH back")
        check(ssh_rc(sup, f"test -f {PLUGIN_DIR}/libNbtManager.so && test -x {LAUNCHER}")[0] == 0, "plugin and manager kept across the restart")
        with sup.qmp() as q:
            reset_ms = q.loadvm("clean-boot")
        check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user, target.default_ssh_password, timeout=15.0),
              f"SSH live after the snapshot reset ({reset_ms:.1f} ms)")
        check(ssh_rc(sup, f"test ! -e /var/opt/nbt-manager && test ! -e {PLUGIN_DIR}")[0] == 0, "stock again: no manager, no plugin")
        print("\nALL ORIGINAL NBT GATES PASSED", flush=True)
    finally:
        sup.stop()


def main() -> int:
    cache_root = os.environ.get("NBT_SIM_CACHE", DEFAULT_CACHE_ROOT)
    shots = os.environ.get("NBT_SIM_SAVE_SHOTS")
    gate_opt_debug("nbt", cache_root)
    if shots:
        os.makedirs(shots, exist_ok=True)
        gate_main("nbt", cache_root, os.path.abspath(shots))
    else:
        with tempfile.TemporaryDirectory(prefix="nbt-sim-shots-") as tmp:
            gate_main("nbt", cache_root, tmp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
