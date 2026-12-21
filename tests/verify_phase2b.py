#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Phase 2B gates: the unit's own iDrive (HmiMain3D) in the simulator.

Needs an image made from a whole /opt and the unit's /etc:

  ./bin/nbt-sim init --target evo --cache-root ~/.cache/nbt-sim-full \\
      --opt <dump>/opt --etc <dump>/etc --qnx-env <tools>
  NBT_SIM_CACHE=~/.cache/nbt-sim-full python3 tests/verify_phase2b.py

iDrive takes about two minutes to start under emulation. Its trace is kept as
phase2b_hmi_trace.log with the screenshots (NBT_SIM_SAVE_SHOTS=<folder>, else a
temporary folder).
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from nbtsim.init_cmd import DEFAULT_CACHE_ROOT  # noqa: E402
from nbtsim.qemu import SimSupervisor  # noqa: E402
from nbtsim.ssh_util import wait_for_ssh  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402
from simtest import check, ssh_ok, ssh_rc  # noqa: E402


def main() -> int:
    target = get_target("evo")
    shot_dir = os.environ.get("NBT_SIM_SAVE_SHOTS") or tempfile.mkdtemp(prefix="nbt-sim-p2b-")
    os.makedirs(shot_dir, exist_ok=True)
    cache_root = os.environ.get("NBT_SIM_CACHE", DEFAULT_CACHE_ROOT)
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

        print("\n=== Gate 1: the unit's iDrive loads and starts ===", flush=True)
        standby = sup.gpu.screenshot(os.path.join(shot_dir, "phase2b_standby.png")).get("center")
        ssh_ok(sup, "rm -f /tmp/hmi.log; ( ( sim-hmi >/tmp/hmi.log 2>&1; echo rc=$? >>/tmp/hmi.log ) & ); echo STARTED")
        log = ""
        window_center = None
        deadline = time.monotonic() + 420.0
        next_ssh = time.monotonic() + 60.0
        while time.monotonic() < deadline and "rc=" not in log:
            time.sleep(2.0)
            # The panel is read on the host: it costs the guest nothing.
            center = sup.gpu.screenshot(os.path.join(shot_dir, "phase2b_run.png")).get("center")
            if center != standby and window_center is None:
                window_center = center
                os.replace(os.path.join(shot_dir, "phase2b_run.png"), os.path.join(shot_dir, "phase2b_window.png"))
            if time.monotonic() >= next_ssh:
                next_ssh = time.monotonic() + 15.0
                try:
                    log = ssh_ok(sup, "cat /tmp/hmi.log", timeout=120.0)
                except Exception as exc:  # the guest is busy loading iDrive
                    print(f"  (no answer yet: {type(exc).__name__})", flush=True)
        trace = ssh_ok(sup, "cat /tmp/hmi-trace.log", timeout=300.0)
        slog = ssh_ok(sup, "sloginfo", timeout=120.0)
        with open(os.path.join(shot_dir, "phase2b_hmi_trace.log"), "w", encoding="utf-8") as fh:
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
        check("FAULT" not in trace.split("mainProcess.exit()")[0], "no crash before it decides to leave")
        print(f"  panel centre while it ran: {window_center} (standby {standby})", flush=True)

        print("\n=== Gate 3: the display after iDrive ends ===", flush=True)
        check("rc=" in log, f"iDrive ended: {log.strip().splitlines()[-1:]}")
        time.sleep(2.0)
        after = sup.gpu.screenshot(os.path.join(shot_dir, "phase2b_after.png"))
        st = sup.gpu.status()
        check(after.get("center") == standby and st.get("order") == [256],
              f"the standby picture has surface 256 again -> {after.get('center')}, order {st.get('order')}")
        layer = ssh_ok(sup, "/opt/sys/bin/LayerManagerControl get layer 0x80000000")
        check("256(0x100)" in layer, "LayerManagerControl still lists surface 256 in iDrive's layer")

        # Where it stops today: the unit's DSI services. This check turns when they exist.
        check("DSI platform initialization - failed" in trace and "AppProcUnit thread not started" in trace,
              "known limit: iDrive leaves when its DSI platform connection fails")
        print("\nALL PHASE 2B GATES PASSED (iDrive starts its graphics; no DSI services yet)", flush=True)
        return 0
    finally:
        sup.stop()


if __name__ == "__main__":
    raise SystemExit(main())
