#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""The unit's own iDrive (HmiMain3D) in the simulator.

Needs the image with iDrive (./setup.sh --firmware DIR):

  python3 tests/verify_idrive.py

iDrive takes about two minutes to start under emulation; the run takes about five. Its trace is kept as
idrive_hmi_trace.log with the screenshots (NBT_SIM_SAVE_SHOTS=<folder>, else a
temporary folder).
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from nbtsim.paths import image_root  # noqa: E402
from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.ssh_util import wait_for_ssh  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402
from simtest import changed, check, chosen_tile, read_bmp, ssh_ok, ssh_rc  # noqa: E402


def main() -> int:
    target = get_target("evo")
    shot_dir = os.environ.get("NBT_SIM_SAVE_SHOTS") or tempfile.mkdtemp(prefix="nbt-sim-p2b-")
    os.makedirs(shot_dir, exist_ok=True)
    cache_root = os.environ.get("NBT_SIM_CACHE") or image_root("evo")
    sup = SimSupervisor(target, profile="verify-2b", cache_root=cache_root, ssh_port=target.default_ssh_port + 20,
                        autostart_ssh=True, fresh_overlay=True, enable_gpu=True, headless_gpu=True)
    sup.start()
    try:
        sup.wait_for_boot(min_count=1, timeout=120.0)
        check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user, target.default_ssh_password,
                           timeout=60.0), "SSH up")
        if ssh_rc(sup, "test -x /opt/hmi/bin/HmiMain3D && test -f /etc/someip/someip.conf")[0] != 0:
            print("SKIPPED: this image has no iDrive or no unit /etc (see this file's header)")
            return 0

        # The coding, before iDrive reads it: the page made at boot, and a change and back.
        coding = ssh_ok(sup, "cat /tmp/sim-coding.log; sim-coding show HMI_ID_VERSION; sim-coding show CID_DISPLAY_RES; "
                             "sim-coding set HMI_BRAND=mini; sim-coding show HMI_BRAND; sim-coding set HMI_BRAND=bmw; "
                             "sim-coding show HMI_BRAND; sim-coding set HMI_BRAND=none; echo set-rc=$?", timeout=120.0)

        print("\n=== Gate 1: the unit's iDrive loads and starts ===", flush=True)
        standby = sup.gpu.screenshot(os.path.join(shot_dir, "idrive_standby.png")).get("center")
        # `exec` moves the subshell's own files: one that keeps the session's pipes (a
        # redirection around the commands leaves it copies) holds the SSH command open
        # until iDrive ends.
        ssh_ok(sup, "rm -f /tmp/hmi.log; ( ( exec </dev/null >/tmp/hmi.log 2>&1; NBT_SIM_GL_STATS=1 sim-hmi; echo rc=$? ) & ); echo STARTED")
        log = most = ""
        window_center = None
        registered_at = None
        deadline = time.monotonic() + 420.0
        next_ssh = time.monotonic() + 60.0
        # Until iDrive has been a client of the MOST service for a minute (its applications
        # start in that time), or it ended.
        while time.monotonic() < deadline and "rc=" not in log:
            if registered_at is not None and time.monotonic() - registered_at >= 60.0:
                break
            time.sleep(2.0)
            # The panel is read on the host: it costs the guest nothing.
            center = sup.gpu.screenshot(os.path.join(shot_dir, "idrive_run.png")).get("center")
            if center != standby and window_center is None:
                window_center = center
                os.replace(os.path.join(shot_dir, "idrive_run.png"), os.path.join(shot_dir, "idrive_window.png"))
            if time.monotonic() >= next_ssh:
                next_ssh = time.monotonic() + 15.0
                try:
                    log = ssh_ok(sup, "cat /tmp/hmi.log", timeout=120.0)
                    most = ssh_ok(sup, "sim-most ctl status", timeout=120.0)
                    if registered_at is None and 'client 1 "HU"' in most:
                        registered_at = time.monotonic()
                except Exception as exc:  # the guest is busy loading iDrive
                    print(f"  (no answer yet: {type(exc).__name__})", flush=True)
        running = "rc=" not in log
        drawn = sup.gpu.screenshot(os.path.join(shot_dir, "idrive_drawn.png"))
        # MENU in the main menu: the overview of the tiles, left with a press.
        ssh_ok(sup, "sim-most ctl key menu", timeout=120.0)
        time.sleep(8.0)
        overview = os.path.join(shot_dir, "idrive_overview.bmp")
        sup.gpu.screenshot(overview)
        tile = chosen_tile(read_bmp(overview)[2], (24, 210, 222, 396))
        ssh_ok(sup, "sim-most ctl push", timeout=120.0)
        time.sleep(8.0)
        # The controller: three turns to the right and a press open My Vehicle from the main menu.
        menu_before = open(os.path.join(shot_dir, "idrive_drawn.png"), "rb").read()
        for step in ("turn 1", "turn 1", "turn 1", "push"):
            ssh_ok(sup, f"sim-most ctl {step}", timeout=120.0)
            time.sleep(8.0)
        time.sleep(10.0)
        sup.gpu.screenshot(os.path.join(shot_dir, "idrive_menu.png"))
        menu_after = open(os.path.join(shot_dir, "idrive_menu.png"), "rb").read()
        # My Vehicle > Vehicle status > Service requirements, a page iDrive draws with its own
        # framebuffers, and out of it: once the picture stayed on it while iDrive went on.
        pages = {}
        for name, steps in (("status", ("turn 3", "push", "key back")), ("service", ("turn 1", "push")), ("left", ("key back",))):
            for step in steps:
                ssh_ok(sup, f"sim-most ctl {step}", timeout=120.0)
                time.sleep(5.0)
            path = os.path.join(shot_dir, f"idrive_{name}.png")
            sup.gpu.screenshot(path)
            context = ssh_ok(sup, "cat /tmp/hmi-context", timeout=120.0)
            state = re.findall(r"StateID=(\d+)", context)
            pages[name] = (state[-1] if state else "", open(path, "rb").read())
        # Gate 11: a snapshot here; the page opened after it, and again after it is loaded.
        def picture(name: str) -> list[bytes]:
            path = os.path.join(shot_dir, f"idrive_{name}.bmp")
            sup.gpu.screenshot(path)
            return read_bmp(path)[2]

        def service_page(name: str) -> list[bytes]:
            for step in ("turn -1", "turn 1", "push"):
                ssh_ok(sup, f"sim-most ctl {step}", timeout=120.0)
                time.sleep(5.0)
            return picture(name)

        saved = picture("snapshot")
        save_ms = sup.snapshots().save("idrive")
        page = service_page("snapshot_page")
        load_ms = sup.snapshots().load("idrive")
        time.sleep(3.0)
        loaded = picture("snapshot_loaded")
        reloaded = changed(saved, loaded), changed(page, service_page("snapshot_page_2"))
        ssh_ok(sup, "sim-most ctl key back", timeout=120.0)
        time.sleep(5.0)
        # Gate 10: an entertainment source takes the one before it off, and iDrive is told in its table.
        ssh_ok(sup, "/opt/mm/bin/audioconn -b 0xc7; /opt/mm/bin/audioconn -b 0x1d0; /opt/mm/bin/audioconn -r 0x1d0",
               timeout=120.0)
        time.sleep(5.0)
        shaders = ssh_ok(sup, "cat /tmp/sim-shaders.log", timeout=120.0)
        gl_stats = ssh_rc(sup, "cat /tmp/sim-gl.*.log", timeout=120.0)[1]
        most = ssh_ok(sup, "sim-most ctl status", timeout=120.0)
        most_values = most
        most_log = ssh_ok(sup, "cat /dev/shmem/sim-most.log", timeout=120.0)
        trace = ssh_ok(sup, "cat /tmp/hmi-trace.log", timeout=300.0)
        slog = ssh_ok(sup, "sloginfo", timeout=120.0)
        with open(os.path.join(shot_dir, "idrive_hmi_trace.log"), "w", encoding="utf-8") as fh:
            fh.write(trace)
        check("ldd:FATAL" not in log, f"every library and symbol resolved: {log.strip().splitlines()[:1]}")
        check("kdMain entry" in log, "iDrive entered its kdMain() through the KD stand-in's main()")
        check("config_loaded -- assertion failed" not in log, "its SOME/IP runtime read the unit's configuration")
        version = [line for line in trace.splitlines() if "STARTUP Hmi Version" in line]
        check(bool(version), f"its own trace is readable: {version[0][:120] if version else trace[:200]!r}")

        print("\n=== Gate 2: LayerManager, window and render device ===", flush=True)
        check("ilm_init ok" in slog, "its LayerManager client connected (ilm_init)")
        check("HMI layer [100] creation: success" in trace, "it set up its HMI layer (0x80000000, surface 256)")
        check("screen_set_window_property_cv 20: '256' -> 0" in trace and "screen_create_window_buffers count=2 -> 0" in trace,
              "it made its window on surface 256")
        configs = [line for line in trace.splitlines() if "eglChooseConfig" in line]
        check(bool(configs) and all("1 config(s)" in line for line in configs), f"EGL has the configuration it asks for: {configs[:1]}")
        contexts = [line for line in trace.splitlines() if "eglCreateContext" in line]
        check(bool(contexts) and not any(line.rstrip().endswith(("-> 0", "-> 0x0", "(nil)")) for line in contexts) and
              "eglMakeCurrent" not in trace, f"its GLES 2 context is current on that window: {contexts[:1]}")
        check("[Ines] Initializing Render Device" in trace, "its render device starts")
        check("FAULT" not in trace, "no crash")

        print("\n=== Gate 3: the MOST service (sim-most) ===", flush=True)
        check("MOSTSubSystem.DSYSMOSTServer 4.5" in most_log, "sim-most registered the service at servicebroker")
        check("DSI platform initialization - succeeded" in trace and "ResponseMOSTClient() : (clientID, deviceID)=(0x0001, 0x0100)" in trace,
              "iDrive's DSI platform connection succeeded: it is MOST client 1 of device 0100")
        check("MT_COMMUNICATION_STATE - OK" in trace and "update event registry" in trace,
              "it received the communication state and the registry")
        holds = [line for line in most.splitlines() if line.startswith("  holds:")]
        check('client 1 "HU"' in most and bool(holds) and "1001" in holds[0] and "CF01" in holds[0],
              f"it announced its FBlocks (ManMachineInterface 10.01, HMIControl CF.01): {holds[:1]}")
        routed = [line for line in most_log.splitlines() if " msg " in line and "-> 1 client(s)" in line]
        check(len(routed) >= 10 and "msg unrouted" not in most_log,
              f"its messages reach their FBlock and the answers come back: {len(routed)} routed")
        check("AppProcUnit thread started" in trace and "mainProcess.run()" in trace and running,
              "its application thread started and it stays in its main loop")

        print("\n=== Gate 4: the display after iDrive ends ===", flush=True)
        ssh_rc(sup, "slay -9 HmiMain3D", timeout=120.0)
        for _ in range(15):
            time.sleep(2.0)
            log = ssh_ok(sup, "cat /tmp/hmi.log", timeout=120.0)
            if "rc=" in log:
                break
        check("rc=" in log, f"iDrive ended: {log.strip().splitlines()[-1:]}")
        time.sleep(2.0)
        after = sup.gpu.screenshot(os.path.join(shot_dir, "idrive_after.png"))
        st = sup.gpu.status()
        check(after.get("center") == standby and st.get("order") == [256],
              f"the standby picture has surface 256 again -> {after.get('center')}, order {st.get('order')}")
        layer = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get layer 0x80000000")
        check("256(0x100)" in layer, "LayerManagerControl still lists surface 256 in iDrive's layer")
        most = ssh_ok(sup, "sim-most ctl status")
        check("client " not in most, "sim-most dropped the client that died")

        print("\n=== Gate 5: shaders and picture ===", flush=True)
        programs = [line for line in shaders.splitlines() if line.startswith("program ")]
        failed = [line for line in shaders.splitlines() if "does not" in line]
        check(len(programs) >= 20 and not failed and "glShaderBinary failed" not in trace,
              f"its binary shaders became GLSL programs that link: {len(programs)}, failures {failed[:2]}")
        check(drawn.get("center") != drawn.get("corner") and drawn.get("center") != standby,
              f"iDrive draws on the panel: centre {drawn.get('center')}, corner {drawn.get('corner')}")
        generic = sum(line.count("(interface)") for line in programs)
        print(f"  {generic} of {2 * len(programs)} shader stages are made from the binary's interface alone: "
              "shapes and textures are right, colours and effects approximate", flush=True)

        print("\n=== Gate 6: the car's coding (sim-coding) ===", flush=True)
        check("/sysetpage written" in coding and "HMI_ID_VERSION = 3 id6_light" in coding
              and "CID_DISPLAY_RES = 3 1440_540" in coding,
              f"the page is made at boot from iDrive's own library and coding.conf: {coding.strip().splitlines()[:1]}")
        check("HMI_BRAND = 2 mini" in coding and "HMI_BRAND = 0 bmw" in coding and "set-rc=1" in coding,
              "sim-coding set changes a function by its value's name and refuses an unknown value")
        check("shm_open /sysetpage:" not in trace and "Unable to access syset page" not in trace,
              "iDrive opened the page")
        refused = [text for text in ("no state defined for current HMI_ID_VERSION", "Unsupported display resolution coded",
                                     "No master language set in coding", "Unknown PRODUKTLINIE coding",
                                     "Unknown BORDNET coding", "No main menu defined for your coding")
                   if text in trace]
        check(not refused, f"iDrive takes its main menu, screen size, language and car line from the coding: {refused}")

        print("\n=== Gate 7: the car's power mode, the language and the texts ===", flush=True)
        check("value D1.02 fn 434: 63" in most_values and "fn 434 op C len 1: 63 from ring -> 1 client(s)" in most_log,
              "sim-most's car node holds the power mode and gave it to iDrive (D1.02 PowerStateDetailed)")
        check("PMD_Fullon_useron" in trace and "Set display language to 2" in trace,
              "iDrive restored its settings: full on, the coded master language (English UK)")
        # Text_fragment.shd, by its hash: the program that draws the labels, and what it drew.
        text_program = re.search(r"^program (\d+): .*fragment 1d33d248c6ed2c60 \(replacement\)", shaders, re.M)
        text_drawn = text_program and re.search(rf"^program {text_program.group(1)}: (\d+) draws, (\d+) vertices", gl_stats, re.M)
        glyphs = int(text_drawn.group(2)) // 6 if text_drawn else 0
        check(bool(text_program) and glyphs >= 30,
              f"it draws its texts with the text shader written for it: {glyphs} glyphs (NBT_SIM_GL_STATS)")

        print("\n=== Gate 8: the display and the controller ===", flush=True)
        check("value D1.02 fn 432: 01" in most_values and "hideBlackscreen" in trace and "m_bDisplayEnabled=1" in trace,
              "the car node reports its display (D1.02 UserMonitorControl) and iDrive enables its picture")
        events = [line for line in trace.splitlines() if "[CCS]35 Sending CHmiControllerEvent" in line]
        check("MsgTooShort" not in trace and len(events) >= 3,
              f"iDrive decodes the controller's reports (E5.03) into events: {len(events)}")
        states = re.findall(r"GraphicalContext: StateID=(\d+)", trace)
        check(tile[0] > 0.5 and tile[1] < 0.05, "MENU in the main menu shows its tiles, the chosen one lit in orange "
              f"({tile[0]:.0%} of it) over its reflection ({tile[1]:.0%} black)")
        check(bool(states) and states[-1] != "3" and menu_after != menu_before,
              f"three turns and a press open a menu: state {states[-1:]}, the panel changed")
        opened = [pages[name][0] for name in ("status", "service", "left")]
        check(opened == ["580", "1307", "580"] and pages["service"][1] != pages["status"][1]
              and pages["left"][1] != pages["service"][1],
              f"My Vehicle's service requirements open and close, the picture with them: states {opened}")
        # The cursor's bar (CursorBG mat_bg), by its hashes: the shaders written for it, its
        # mesh stretched over the item by size_x.
        cursor = re.search(r"^program (\d+): vertex bd0d8799b21557fc \(replacement\) "
                           r"fragment d631fdc3565b00b1 \(replacement\)", shaders, re.M)
        cursor_block = cursor and re.search(rf"^program {cursor.group(1)}: (\d+) draws.*\n((?:  .*\n)*)", gl_stats, re.M)
        cursor_size = cursor_block and re.search(r"^  size_x = (\S+)", cursor_block.group(2), re.M)
        check(bool(cursor_size) and float(cursor_size.group(1)) > 0,
              f"it draws the cursor with the shaders written for it, over the item: "
              f"{cursor_block.group(1) + ' draws, size_x ' + cursor_size.group(1) if cursor_size else 'not drawn'}")
        print("\n=== Gate 9: the cluster's clock and trip computer ===", flush=True)
        shown = re.search(r"value E0\.00 fn 515: 00 00 01 (\w\w) (\w\w) \w\w (\w\w) \w\w (\w\w) (\w\w) (\w\w)", most_values)
        year = int(shown.group(5) + shown.group(6), 16) if shown else 0
        when = (f"{int(shown.group(1), 16):02}:{int(shown.group(2), 16):02}, {int(shown.group(3), 16)}/"
                f"{int(shown.group(4), 16)}/{year}" if shown else repr(most_values[:80]))
        check(year >= 2025, f"the guest keeps the host's time (sim-rtc) and the car node holds it (E0.00 ShowTimeDate): {when}")
        check(re.search(r"E0\.00 fn 515 op C len 11: .* -> 1 client\(s\)", most_log) is not None and
              re.search(r"E0\.00 fn 509 op C len 12: .* -> 1 client\(s\)", most_log) is not None,
              "iDrive asked for the cluster's time and trip computer averages, and got them (E0.00 515, 509)")
        check(re.search(r"05\.00 fn 21F op C len 3: 0A 00 00.* -> 1 client\(s\)", most_log, re.I) is not None,
              "iDrive asked for the terminal (Vehicle 05.00 TerminalStatus) and got 15: My Vehicle's rows are available")
        print("\n=== Gate 10: sound ===", flush=True)
        def smoke(connection: str) -> tuple[str, dict, dict]:
            before = sup.gpu.audio()
            out = ssh_ok(sup, f"{connection}LD_LIBRARY_PATH=/opt/mm/lib:$LD_LIBRARY_PATH audio-smoke 1 1000; "
                              "sim-most ctl conn list; sim-ioamp status; cat /dev/shmem/sim-ioamp.log", timeout=120.0)
            time.sleep(1.0)
            return out, before, sup.gpu.audio()

        # As in a car: a program is heard once its audio connection is built (`audioconn`).
        out, before, after = smoke("")
        check("AUDIO_SMOKE: PASS" in out and after["loud_frames"] == before["loud_frames"],
              f"without its connection a program plays, not heard: {after['loud_frames'] - before['loud_frames']} loud frames")
        out, before, after = smoke("/opt/mm/bin/audioconn -b 0xb8; ")
        frames = after["frames"] - before["frames"]
        loud = after["loud_frames"] - before["loud_frames"]
        check("BuildHighSyncConnection(0xb8) CMCommand successfully executed" in out and "AUDIO_SMOKE: PASS" in out and
              "input_stereo_3 opened by" in out,
              "with it (0xb8) a libasound program plays through dev-libasound into sim-ioamp (A2I)")
        check(after["ring"] and frames >= 40000 and loud >= 40000 and after["peak"] >= 6000,
              f"the host got its sound: {frames} frames, {loud} loud, peak {after['peak']}")
        # The source changes made while iDrive ran (it is stopped in Gate 3).
        tables = re.findall(r"03\.00 fn C03 op C len \d+: ([0-9A-F ]+?) from \w+ -> (\d+) client", most_log)
        check([t[0] for t in tables[-3:]] == ["00 00 01 C1 00 00 C7 00", "00 00 01 C1 00 01 D0 00", "00 00 01 C1 00"]
              and all(int(t[1]) >= 1 for t in tables[-3:]),
              f"Bluetooth, then a program's source in its place, then none: iDrive reads each table: {tables[-3:]}")
        print("\n=== Gate 11: a snapshot with iDrive ===", flush=True)
        check(changed(saved, page) > 10000 and reloaded == (0, 0),
              f"saved in {save_ms:.0f} ms, loaded in {load_ms:.0f} ms: iDrive's picture and a page opened from it are "
              f"the same: {reloaded} points differ")
        sup.stop()
        sup.fresh_overlay, sup.snapshot = False, "idrive"
        begun = time.monotonic()
        sup.start()
        check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user, target.default_ssh_password,
                           timeout=30.0), "a new session goes on from it: SSH up")
        took = time.monotonic() - begun
        again = changed(saved, picture("snapshot_session")), changed(page, service_page("snapshot_page_3"))
        check(again == (0, 0), f"iDrive is there {took:.0f} s after the start, with the same pictures: {again} points differ")
        print("\nALL IDRIVE GATES PASSED (iDrive runs as a MOST client, coded, draws its menus with texts, "
              "follows the controller, shows the car's time; the unit's sound reaches the host)", flush=True)
        return 0
    except Exception:
        # What the guest printed and what the panel shows, for a run that stopped answering.
        try:
            # Where the processor is (three samples), and whether the console still answers.
            with sup.qmp() as q:
                for _ in range(3):
                    regs = q.hmp("info registers")
                    print("  cpu: " + " ".join(regs.split()[:40]), flush=True)
                    time.sleep(1.0)
                # The disk is a USB one: the controller's registers and the interrupt controller.
                for line in ("xp /8wx 0x10008020", "info pic", "info usb"):
                    print(f"  {line}: " + " | ".join(q.hmp(line).splitlines()[:60]), flush=True)
            sup.send_serial("pidin -F '%a %b %N %p %J %B'")
            time.sleep(20.0)
            with open(os.path.join(shot_dir, "idrive_serial.log"), "w", encoding="utf-8") as fh:
                fh.write(sup.read_serial_log())
            sup.gpu.screenshot(os.path.join(shot_dir, "idrive_failed.png"))
            print(f"the guest's serial log and the panel are in {shot_dir}", flush=True)
        except Exception as exc:
            print(f"(no serial log or picture: {exc})", flush=True)
        raise
    finally:
        sup.stop()


if __name__ == "__main__":
    raise SystemExit(main())
