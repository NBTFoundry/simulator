<!-- SPDX-License-Identifier: MPL-2.0 -->
# NBTFoundry Simulator

A BMW head unit on a Linux PC, to test NBT Manager before a release. It runs the published
manager, its applications and, on NBT EVO, the unit's own iDrive, all unmodified.

| | NBT EVO | NBT |
| --- | --- | --- |
| Processor | ARM (emulated) | x86 (KVM) |
| iDrive | the unit's own, from your firmware | not there: the manager shows alone |
| Controller, phone, applications, sound | yes | yes |
| Ready in | about 2 min with iDrive | seconds |

It holds no BMW or QNX files: it makes its image from your own firmware dump and toolchain.

## What you need

| Input | Where `init` looks (option) | For |
| --- | --- | --- |
| QNX 6.5 SP1 toolchain (`env.sh`, `qcc`, `mkifs`) | `~/src/tools/qnx-6.5sp1-tools` (`--qnx-env`) | both |
| An NBT EVO firmware's `/opt` and `/etc` | `~/src/reverse/opt` (`--opt`, `--etc`) | NBT EVO |
| NBT's `opt/sys` files, for the controller: `tools/nbt_unit_opt.py <psdzdata>/swe <dir>` takes them from BMW's flash data | `~/src/reverse/nbt-original/opt` (`--opt`) | NBT |
| QEMU (`qemu-system-arm`, `qemu-system-i386`), SDL2, Mesa EGL and GLES 2, Python 3, `openssl` | the system | both |
| `arm-linux-gnueabihf-gcc` and what U-Boot's build needs | the system (`UBOOT_CROSS`) | NBT EVO |
| The [SDK](https://github.com/NBTFoundry/sdk) checked out beside this repository | `../sdk` (`SDK_DIR`) | both |

## Set up

```sh
git submodule update --init      # U-Boot and QEMU's QNX board support (NBT EVO)
make host                        # the window

# NBT EVO with iDrive (3 min, 1.1 GB)
./bin/nbt-sim init --target evo --cache-root ~/.cache/nbt-sim-full \
  --opt ~/src/reverse/opt --etc ~/src/reverse/etc
# NBT (seconds)
./bin/nbt-sim init --target nbt
```

- `init --target evo --minimal-opt` makes a small NBT EVO without iDrive.
- After an update of this repository, run `make host` and `init --skip-qcow2` again: the disk stays.
- Releases to install go in `~/.cache/nbt-sim/releases` (`nbt-manager-<version>[-x86].nbtr`).

## In a window

```sh
./bin/nbt-sim install-desktop    # "NBT EVO simulator" and "NBT simulator" in the application menu
./bin/nbt-sim app                # or from a terminal (--target nbt, --release FILE|none, --keep)
```

It starts a clean unit with the newest release installed. On NBT EVO open the manager in
MENU > Media/Radio > App Manager.

| Keyboard, mouse | iDrive controller |
| --- | --- |
| Up / Down, wheel | turn |
| Enter, Space, left click | press |
| Left / Right, Shift+Up / Shift+Down | tilt |
| Backspace, Esc, right click | BACK |
| Home, M / O | MENU / OPTION |

- **Drop a release** (`.nbtr`) on the window to install or update the manager. An older one is
  refused, as in a car.
- **Drop an application** (`.nbt`) with the manager open, then confirm Install on the screen.
- Closing the window stops the unit. Needs X11 or XWayland.
- Started from the menu, it writes `~/.cache/nbt-sim/app-<target>.log`.

## Before a manager release

```sh
./bin/nbt-sim release-check                    # a build of ../manager's HEAD, both units
./bin/nbt-sim release-check --version 0.51.1   # a published release
./bin/nbt-sim release-check --targets evo --no-apps --evo-release manager.nbtr
```

On both units side by side, about 25 minutes:

1. **Manager**: installed, opened from iDrive's menu, controlled, closed.
2. **Self test**: the manager's own, started from the phone and answered with the controller.
3. **Applications**: every one in the public catalog is installed from the phone, opened, left
   with BACK. It must keep running, leave processor time to the rest of the unit, be heard if it
   plays (NBT EVO: through an audio connection, as in a car) and give the driver's music back.
4. **64 applications** installed at once.

The report, logs and pictures are in `~/.cache/nbt-sim/release-check/<time>/`; the exit status is 0
when everything passed.

**Known problems** of released applications, which are not the manager's, are in
[host/nbtsim/known-problems.json](host/nbtsim/known-problems.json): shown in the report, they do not
fail it. An entry covers one problem of one version, so anything new still fails.

Building needs `QNX_ENV`, `QNX_SCREEN_LIBDIR` and `RHMI_LIBDIR` (and `QNX_SCREEN_LIBDIR_X86`,
`RHMI_LIBDIR_X86` for NBT), as the manager's own build does.

One application, or your own package:

```sh
python3 tools/app_sweep.py --only doom,gauges
python3 tools/app_sweep.py my-app-1.0.0-x86.nbt
python3 tools/app_sweep.py --target evo --cache-root ~/.cache/nbt-sim-full my-app-1.0.0.nbt
```

## From the command line

Every command takes `--target evo|nbt`; the two units run side by side (SSH on 2222 and 2223).

```sh
./bin/nbt-sim up --headless &            # stays until `down`; without --headless in a window
./bin/nbt-sim ssh "uname -a"
./bin/nbt-sim ssh "sim-most ctl turn 1"  # the controller: turn, push, tilt, key back
./bin/nbt-sim screenshot panel.png
./bin/nbt-sim snapshot save here         # and: snapshot load here
./bin/nbt-sim down
```

How each part works, its controls and its logs: [docs/how-it-works.md](docs/how-it-works.md).

## Limits

- It is not a car: a release still needs one. Speed, glitches in the sound and how much
  processor time is left differ from a real unit.
- No engine computer or other units, touch screen, camera, Bluetooth, radio or media player.
  iDrive's screens for them are empty.
- iDrive's colours and glows are approximate.
- My Vehicle has no range, driving information or vehicle status.
- NBT has no iDrive, and its display follows the firmware's code, not a unit.

## Tests

```sh
make test                                  # on the host, seconds
python3 tests/verify_phase1.py             # boot, network, disk, snapshots
python3 tests/verify_phase2a.py            # the picture, the manager's menu
python3 tests/verify_nbt.py                # NBT, 75 s
export NBT_SIM_CACHE=~/.cache/nbt-sim-full
python3 tests/verify_phase2b.py            # iDrive and its sound, 5 min
python3 tests/verify_manager.py            # a release in iDrive, 2 min
```

`NBT_SIM_SAVE_SHOTS=<folder>` keeps the pictures. `NBT_SIM_EVO_RELEASE`, `NBT_SIM_X86_RELEASE` and
`NBT_SIM_X86_APP` choose the files, else the newest in `~/.cache/nbt-sim`.

## Licence

MPL-2.0; the submodules keep theirs (U-Boot GPL-2.0, the board support Apache-2.0).

BMW, NBT and iDrive are trademarks of BMW AG; QNX is a trademark of BlackBerry Limited. This
project is not affiliated with or endorsed by either.
