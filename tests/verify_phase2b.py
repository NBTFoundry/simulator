#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""Phase 2B gates: the unit's own iDrive (HmiMain3D) in the simulator.

Needs an image made from a whole /opt and the unit's /etc:

  ./bin/nbt-sim init --target evo --cache-root ~/.cache/nbt-sim-full \\
      --opt <dump>/opt --etc <dump>/etc --qnx-env <tools>
  NBT_SIM_CACHE=~/.cache/nbt-sim-full python3 tests/verify_phase2b.py

iDrive takes about two minutes to start under emulation.
"""
from __future__ import annotations

import os
import sys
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
    cache_root = os.environ.get("NBT_SIM_CACHE", DEFAULT_CACHE_ROOT)
    sup = SimSupervisor(target, profile="verify-2b", cache_root=cache_root, ssh_port=target.default_ssh_port + 20,
                        autostart_ssh=True, fresh_overlay=True)
    sup.start()
    try:
        sup.wait_for_boot(min_count=1, timeout=120.0)
        check(wait_for_ssh(target.default_ssh_host, sup.ssh_port, target.default_ssh_user, target.default_ssh_password,
                           timeout=60.0), "SSH up")
        if ssh_rc(sup, "test -x /opt/hmi/bin/HmiMain3D && test -f /etc/someip/someip.conf")[0] != 0:
            print("SKIPPED: this image has no iDrive or no unit /etc (see this file's header)")
            return 0

        print("\n=== Gate 1: the unit's iDrive loads and starts ===", flush=True)
        ssh_ok(sup, "rm -f /tmp/hmi.log; (sim-hmi >/tmp/hmi.log 2>&1 &); echo STARTED")
        log = slog = ""
        deadline = time.monotonic() + 300.0
        while time.monotonic() < deadline:
            time.sleep(10.0)
            log = ssh_ok(sup, "cat /tmp/hmi.log", timeout=120.0)
            slog = ssh_ok(sup, "sloginfo", timeout=120.0)
            if "ldd:FATAL" in log or "[LMGR] ilm_init" in slog:
                break
        check("ldd:FATAL" not in log, f"every library and symbol resolved: {log.strip().splitlines()[-1:]}")
        check("kdMain entry" in log, "iDrive entered its kdMain() through the KD stand-in's main()")
        check("config_loaded -- assertion failed" not in log, "its SOME/IP runtime read the unit's configuration")
        check("[LMGR] ilm_init" in slog, "it reached the LayerManager client (ilm_init)")
        # Where it stops today: no LayerManager service. This check turns when one exists.
        check("can not open resource manager /dev/layermanager" in slog,
              "known limit: /dev/layermanager is not served yet")
        print("\nALL PHASE 2B GATES PASSED (iDrive starts; no LayerManager service yet)", flush=True)
        return 0
    finally:
        sup.stop()


if __name__ == "__main__":
    raise SystemExit(main())
