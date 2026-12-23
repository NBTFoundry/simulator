<!-- SPDX-License-Identifier: MPL-2.0 -->
# NBTFoundry Simulator

A BMW head unit on a Linux PC, to test NBT Manager before a release. It runs the published
manager, its applications and the unit's own iDrive, all unmodified.

| | NBT EVO | NBT | EntryNav2 |
| --- | --- | --- | --- |
| System, processor | QNX, ARM (emulated) | QNX, x86 (KVM) | Linux, ARM (emulated) |
| iDrive | the unit's own, from your firmware | not there: the manager shows alone | the unit's own, from BMW's flash data |
| Controller, sound | yes | yes | yes |
| NBT Manager, applications, phone | yes | yes | in progress: installed, opened from iDrive, reached by a phone; no window, no applications yet |
| First start in a window | 45 s with iDrive | 12 s | 25 s |
| The next ones | 2 s | 1 s | 2 s |

It holds no BMW or QNX files: it makes its images from your own firmware and toolchain.

## Set up

```sh
git clone https://github.com/NBTFoundry/simulator && cd simulator
./setup.sh --qnx ~/qnx650 --firmware ~/my-nbt-evo     # NBT EVO and NBT
./setup.sh --qnx ~/qnx650                             # NBT only
./setup.sh --psdzdata ~/psdzdata                      # EntryNav2 only
```

Then start "NBT EVO simulator", "NBT simulator" or "EntryNav2 simulator" from the application
menu, or run `./bin/nbt-sim app`. All the folders together set up all three.

| Option | Folder | For |
| --- | --- | --- |
| `--qnx` | QNX SDP 6.5 SP1 for Linux: `host/` and `target/`, or a folder with an `env.sh` | NBT EVO, NBT |
| `--firmware` | a copy of an NBT EVO's `/opt` and `/etc`, as `opt/` and `etc/` | NBT EVO |
| `--psdzdata` | BMW's flash data (PSdZData, with `swe/`) | EntryNav2; NBT's controller (without it NBT's keys do nothing) |

`setup.sh`:

- checks the PC and prints the command that installs what is missing (Debian, Ubuntu, Fedora,
  Arch); `--check` does only that,
- gets the submodules, builds the window and the units' images (a few minutes; 1.1 GB for NBT
  EVO, 2.5 GB and 90 MB of downloads for EntryNav2), downloads the newest NBT Manager and adds the menu entries,
- needs no root, and remembers the folders: after `git pull`, run `./setup.sh` again.

It needs an x86-64 Linux desktop with X11 or XWayland and Python 3.9. NBT is fast with KVM only.
EntryNav2 needs e2fsprogs 1.47.1 (Ubuntu 25.04, Debian 13, Fedora 41).

## In a window

```sh
./bin/nbt-sim app                 # NBT EVO; --target nbt|entrynav2, --release FILE|none, --keep, --boot
./bin/nbt-sim get-manager         # the newest NBT Manager, or: get-manager 0.52.0
```

It starts a clean unit, NBT EVO and NBT with the newest downloaded release installed. On NBT EVO open the manager
in MENU > Media/Radio > App Manager.

The first start boots the unit and saves it; the next ones are there in 2 s, clean each time. A new release or `./setup.sh` makes the next start a first one
again. `--boot` always boots; `--keep` goes on with the disk as you left it.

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
./bin/nbt-sim release-check                    # a build of ../manager's HEAD, NBT EVO and NBT
./bin/nbt-sim release-check --version 0.51.1   # a published release
./bin/nbt-sim release-check --targets evo --no-apps --evo-release manager.nbtr
./bin/nbt-sim release-check --targets entrynav2   # its gate alone; needs NBT_TOOLCHAIN
```

On NBT EVO and NBT side by side, about 15 minutes:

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

Building a manager needs `QNX_ENV`, `QNX_SCREEN_LIBDIR` and `RHMI_LIBDIR` (and
`QNX_SCREEN_LIBDIR_X86`, `RHMI_LIBDIR_X86` for NBT), as its own build does.

One application, or your own package:

```sh
python3 tools/app_sweep.py --only doom,gauges
python3 tools/app_sweep.py my-app-1.0.0-x86.nbt
python3 tools/app_sweep.py --target evo my-app-1.0.0.nbt
```

## From the command line

`./bin/nbt-sim --help` lists the commands. Each takes `--target evo|nbt|entrynav2`;
the units run side by side (SSH on 2222, 2223 and 2227).

```sh
./bin/nbt-sim up --headless &            # stays until `down`; without --headless in a window
./bin/nbt-sim ssh "uname -a"
./bin/nbt-sim ssh "sim-most ctl turn 1"  # the controller: turn, push, tilt, key back
./bin/nbt-sim screenshot panel.png
./bin/nbt-sim snapshot save here         # and: snapshot load here
./bin/nbt-sim up --snapshot here &       # a later session goes on from it, without booting
./bin/nbt-sim down
```

On EntryNav2 the controller's command is `/nbt-sim/bin/sim-most`.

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
python3 tests/verify_nbt.py                # NBT, 75 s
python3 tests/verify_entrynav2.py          # EntryNav2, 80 s
python3 tests/verify_entrynav2_manager.py  # EntryNav2: a release in iDrive, 80 s
python3 tests/verify_app.py                # the window and its fast start, on Xvfb
python3 tests/verify_boot.py               # NBT EVO: boot, network, disk, snapshots
python3 tests/verify_screen.py             # NBT EVO: the picture, the manager's menu
python3 tests/verify_idrive.py             # NBT EVO: iDrive and its sound, 5 min
python3 tests/verify_manager.py            # NBT EVO: a release in iDrive, 2 min
```

`NBT_SIM_SAVE_SHOTS=<folder>` keeps the pictures. `NBT_SIM_EVO_RELEASE`, `NBT_SIM_X86_RELEASE`,
`NBT_SIM_ENTRYNAV2_RELEASE` and `NBT_SIM_X86_APP` choose the files, else the newest in `~/.cache/nbt-sim`.

## The repository

| Folder | Holds |
| --- | --- |
| `bin/`, `host/` | the `nbt-sim` command and the window |
| `guest/` | what runs in the units: shared, `evo`, `nbt`, `entrynav2` |
| `common/` | what both sides share |
| `tools/` | the application sweep, the manager's build for the check |
| `tests/` | the tests above |
| `docs/` | how it works |

## Licence

MPL-2.0; the submodules keep theirs (U-Boot GPL-2.0, the board support Apache-2.0), and the patch
of the Linux kernel is under GPL-2.0, as the kernel.

BMW, NBT and iDrive are trademarks of BMW AG; QNX is a trademark of BlackBerry Limited; Linux is
a trademark of Linus Torvalds. This project is not affiliated with or endorsed by any of them.
