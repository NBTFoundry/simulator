#!/usr/bin/env python3
# SPDX-License-Identifier: MPL-2.0
"""An owner's update, live (host/nbtsim/update.py): a unit with the NBT Manager most owners have, an
application, settings of both and a paired phone gets the new release from that phone, confirmed on
the car. Everything has to be there afterwards, and to work, also once iDrive has started again.
Then the next version of the application and of the manager come as patches (host/nbtsim/patch.py),
and one that the unit cannot use is refused for the full package.

  python3 tests/verify_update.py [--target nbt] [--release FILE] [--from X.Y.Z] [--app doom]

--release: the new one (default: the newest in ~/.cache/nbt-sim/releases). --from: the one before
(default: the newest stable release for this unit, else its newest beta), downloaded when it is not
there. --app: an application of the catalog that the one before runs. --manager: the checkout whose
tools/patch_package.py makes the patches (default ../manager). NBT runs under the QEMU lock,
as in tests/verify_nbt.py.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import time

from simtest import ROOT, check, newest_release, release_info

from nbtsim import catalog, drive, patch, update
from nbtsim.manager import fetch_release, number_of
from nbtsim.phone import SimPhone, install_package
from nbtsim.qemu import SimSupervisor
from nbtsim.targets import get_target


def patches(sup: SimSupervisor, phone: SimPhone, manager: str, release: str, package: str, app: str) -> None:
    """The next version of the application, then of the manager, each as a patch."""
    sequence = int(release_info(release)[1]["sequence"])
    version, newer = number_of(sequence), number_of(sequence + 1)
    with tempfile.TemporaryDirectory() as folder:
        def path(name: str) -> str:
            return os.path.join(folder, name)

        def sent(name: str) -> list[str]:
            return install_package(phone, path(name), shown=lambda: drive.shown_screen(sup) == "review")

        update.open_manager(sup)
        was = phone.apps()[app][0]
        patch.following(package, patch.apps_key(), path("app.nbt"), version=f"{was}-next")
        patch.make(manager, package, path("app.nbt"), patch.apps_key(), path("app.nbtd"))
        patch.following(release, patch.manager_key(), path("manager.nbtr"), sequence=str(sequence + 1))
        patch.make(manager, release, path("manager.nbtr"), patch.manager_key(), path("manager.nbtd"))
        patch.make(manager, package, path("app.nbt"), patch.apps_key(), path("other-app.nbtd"), other=True)
        patch.make(manager, release, path("manager.nbtr"), patch.manager_key(), path("other-manager.nbtd"), other=True)
        for name, full in (("app.nbtd", "app.nbt"), ("manager.nbtd", "manager.nbtr")):
            print(f"  {name}: {os.path.getsize(path(name))} bytes for {os.path.getsize(path(full))}", flush=True)

        for name in ("other-app.nbtd", "other-manager.nbtd"):
            result = sent(name)
            check(result[1:2] == ["full"], f"{name}, for a version the unit does not have: {' '.join(result[1:])}")
            check(drive.shown_screen(sup) != "review", f"nothing of it on the screen ({drive.shown_screen(sup)})")

        owner = {name: text for name, text in update.kept(sup).items() if name != f"state/{app}/installed"}
        result = sent("app.nbtd")
        check(result[1:2] == ["installed"], f"{app}'s patch: {' '.join(result[1:])}")
        check(phone.apps()[app][0] == f"{was}-next", f"{app} is {phone.apps()[app][0]}")
        wrong = update.wrong(sup, phone, app, owner, version) + update.used(sup, app)
        check(not wrong, "; ".join(wrong) or f"{app} runs, with its settings")

        owner = update.kept(sup)
        update.send(sup, phone, path("manager.nbtr"), path("manager.nbtd"))
        wrong = update.wrong(sup, phone, app, owner, newer)
        check(not wrong, "; ".join(wrong) or f"the manager is {newer}, everything else as before")
        times = [line for line in drive.manager_log(sup).splitlines() if re.search(r"(verification|patched release|install copy) .*\d ms", line)]
        print("  " + "\n  ".join(times[-8:]), flush=True)
        update.restart(sup)
        wrong = update.wrong(sup, phone, app, owner, newer) + update.used(sup, app)
        check(not wrong, "; ".join(wrong) or "the same once iDrive has started again")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", choices=("evo", "nbt", "entrynav2"), default="evo")
    parser.add_argument("--release", help="the new manager release")
    parser.add_argument("--from", dest="old", default="", help="the version before")
    parser.add_argument("--app", default="doom")
    parser.add_argument("--manager", default=os.path.join(os.path.dirname(ROOT), "manager"), help="the manager's checkout")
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

            print("\n=== The next versions, as patches ===", flush=True)
            update.open_manager(sup)
            patched = patch.taken(phone)
            if patched:
                patches(sup, phone, os.path.abspath(args.manager), release, package, app)
                shot("patched")
            else:
                print(f"  not checked: {version} takes no patches", flush=True)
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
    print(f"summary: update OK, from {old} by phone, nothing lost, {'patches taken' if patched else 'no patches'} ({time.monotonic() - begun:.0f} s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
