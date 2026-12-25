#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""An owner's update, live (host/nbtsim/update.py): a unit with the NBT Manager most owners have, an
application, settings of both and a paired phone gets the new release from that phone, confirmed on
the car. Everything has to be there afterwards, and to work, also once iDrive has started again.

  python3 tests/verify_update.py [--target nbt] [--release FILE] [--from X.Y.Z] [--app doom]

--release: the new one (default: the newest in ~/.cache/nbt-sim/releases). --from: the one before
(default: the newest stable release for this unit, else its newest beta), downloaded when it is not
there. --app: an application of the catalog that the one before runs. NBT runs under the QEMU lock,
as in tests/verify_nbt.py.
"""
from __future__ import annotations

import argparse
import os
import sys
import time

from simtest import check, newest_release, release_info

from nbtsim import catalog, drive, update
from nbtsim.manager import fetch_release, number_of
from nbtsim.phone import SimPhone
from nbtsim.qemu import SimSupervisor
from nbtsim.targets import get_target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", choices=("evo", "nbt", "entrynav2"), default="evo")
    parser.add_argument("--release", help="the new manager release")
    parser.add_argument("--from", dest="old", default="", help="the version before")
    parser.add_argument("--app", default="doom")
    parser.add_argument("--cache-root", default=None, help="the image's folder")
    args = parser.parse_args()
    release = args.release or newest_release(args.target)
    if not release:
        raise SystemExit("verify_update: no manager release")
    version = number_of(int(release_info(release)[1]["sequence"]))  # as the unit will name it
    old = args.old or update.pick(update.published(), args.target, version)
    if not old:
        raise SystemExit(f"verify_update: no published release before {version} for this unit")
    before = fetch_release(old, args.target)
    package = catalog.packages(args.target, [args.app])[0]
    kwargs = {"cache_root": args.cache_root} if args.cache_root else {}
    target = get_target(args.target)
    sup = SimSupervisor(target, profile="update", ssh_port=target.default_ssh_port + 30, fresh_overlay=True,
                        headless_gpu=True, **kwargs)
    begun = time.monotonic()
    shots = os.environ.get("NBT_SIM_SAVE_SHOTS")
    if shots:
        os.makedirs(shots, exist_ok=True)

    def shot(name: str) -> None:
        if shots:
            sup.gpu.screenshot(os.path.join(shots, f"{name}.png"))

    try:
        print(f"=== NBT Manager {old} with {os.path.basename(package)}, as an owner has it ===", flush=True)
        sup.start()
        sup.wait_for_boot(timeout=300.0)
        drive.install_release(sup, before)
        phone = SimPhone(sup)
        try:
            phone.trust()
            app = update.settle_in(sup, phone, package)
            check(not update.used(sup, app), f"{app} runs")
            owner = update.kept(sup)
            check(len(owner) > len(update.CHOICES), f"{len(owner)} files of the owner: {' '.join(sorted(owner))}")
            wrong = update.wrong(sup, phone, app, owner, old)
            shot("before")
            check(not wrong, "; ".join(wrong) or "the old manager shows the choices")

            print(f"\n=== {version} sent from the phone, confirmed on the car ===", flush=True)
            update.send(sup, phone, release)
            wrong = update.wrong(sup, phone, app, owner, version)
            shot("after")
            check(not wrong, "; ".join(wrong) or "the application, both's settings and the phone are as before")
            wrong = update.used(sup, app)
            check(not wrong, "; ".join(wrong) or f"{app} runs")

            print("\n=== iDrive started again ===", flush=True)
            update.restart(sup)
            wrong = update.wrong(sup, phone, app, owner, version) + update.used(sup, app)
            shot("restarted")
            check(not wrong, "; ".join(wrong) or "the same, with the release's own plugin")
        except BaseException:
            shot("failed")
            if shots:
                with open(os.path.join(shots, "manager.log"), "w", encoding="utf-8") as fh:
                    fh.write(drive.manager_log(sup))
                with open(os.path.join(shots, "unit.txt"), "w", encoding="utf-8") as fh:
                    fh.write(drive.what_runs(sup))
            raise
        finally:
            phone.close()
    except (AssertionError, RuntimeError, TimeoutError, OSError) as exc:
        print(exc, flush=True)
        print(f"summary: update from {old} FAILED: {exc}"[:400], flush=True)
        return 1
    finally:
        sup.stop()
    print(f"summary: update OK, from {old} by phone, nothing lost ({time.monotonic() - begun:.0f} s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
