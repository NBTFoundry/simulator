<!-- SPDX-License-Identifier: MPL-2.0 -->
# NBTFoundry Simulator

A BMW head unit on a Linux PC, to test NBT Manager before a release. It runs the published
manager, its applications and the unit's own iDrive, all unmodified.

| | NBT EVO | NBT | EntryNav2 |
| --- | --- | --- | --- |
| System, processor | QNX, ARM (emulated) | QNX, x86 (KVM) | Linux, ARM (emulated) |
| iDrive | the unit's own, from your firmware | the unit's own, from BMW's flash data | the unit's own, from BMW's flash data |
| Controller, sound | yes | yes | yes |
| NBT Manager, applications, phone | yes | yes | yes, not every application |
| First start in a window | 45 s | 20 s | 25 s |
| The next ones | 2 s | 1 s | 2 s |

It holds no BMW or QNX files: it makes its images from your own firmware and toolchain.

## Set up

```sh
git clone https://github.com/NBTFoundry/simulator && cd simulator
./setup.sh --qnx ~/qnx650 --firmware ~/my-nbt-evo --psdzdata ~/psdzdata     # all three
./setup.sh --qnx ~/qnx650 --firmware ~/my-nbt-evo --units evo               # NBT EVO only
./setup.sh --qnx ~/qnx650 --psdzdata ~/psdzdata --units nbt                 # NBT only
./setup.sh --psdzdata ~/psdzdata                                            # EntryNav2 only
```

Then `./bin/nbt-sim up`, or "NBT EVO simulator", "NBT simulator" or "EntryNav2 simulator" in the
application menu.

| Option | Folder | For |
| --- | --- | --- |
| `--qnx` | QNX SDP 6.5 SP1 for Linux: `host/` and `target/`, or a folder with an `env.sh` | NBT EVO, NBT |
| `--firmware` | a copy of an NBT EVO's `/opt` and `/etc`, as `opt/` and `etc/` | NBT EVO |
| `--psdzdata` | BMW's flash data (PSdZData, with `swe/`) | EntryNav2, and NBT's iDrive (without it NBT shows the manager alone, and its keys do nothing) |

`setup.sh`:

- checks the PC and prints the command that installs what is missing (Debian, Ubuntu, Fedora,
  Arch); `--check` does only that,
- gets the submodules, builds the window and the units' images (a few minutes; 1.1 GB for NBT
  EVO, 0.4 GB for NBT, 2.5 GB and 90 MB of downloads for EntryNav2), downloads the newest NBT Manager and adds the menu entries,
- needs no root, and remembers the folders: after `git pull`, run `./setup.sh` again.

It needs an x86-64 Linux desktop with X11 or XWayland and Python 3.9. NBT is fast with KVM only.
EntryNav2 needs e2fsprogs 1.47.1 (Ubuntu 25.04, Debian 13, Fedora 41).

## In a window

```sh
./bin/nbt-sim up                  # NBT EVO; --target nbt|entrynav2, --release FILE|none, --keep, --boot
./bin/nbt-sim get-manager         # the newest NBT Manager, or: get-manager 0.52.0
```

Or start it from the application menu. The first start boots the unit, installs the newest downloaded
manager and saves it; the next ones are there in 2 s, clean each time. `--keep` goes on with the
disk as you left it. A new release or `./setup.sh` makes the next start a first one again.

| Keyboard, mouse | iDrive controller |
| --- | --- |
| Up / Down, wheel | turn |
| Enter, Space, left click | press |
| Left / Right, Shift+Up / Shift+Down | tilt |
| Backspace, Esc, right click | BACK |
| Home, M / O | MENU / OPTION |
| Ctrl + left click or drag | a finger on the touch screen (NBT EVO) |

Press, BACK, MENU and OPTION are held as long as the key is: hold BACK for 2 s to leave an application.

- **NBT Manager** is in MENU > Media/Radio > App Manager, on NBT in MENU > Multimedia > App Manager.
- **Drop a release** (`.nbtr`) on the window to install or update the manager. An older one is
  refused, as in a car.
- **Drop an application** (`.nbt`) with the manager open, then confirm Install on the screen (Up, Enter).
- Closing the window stops the unit.

## Test an application

Without a window, for scripts and agents. Each command returns when it is done, with 0 when it worked:

```sh
./bin/nbt-sim up --headless -d        # returns when the unit is ready
./bin/nbt-sim open                    # NBT Manager, from iDrive's menu
./bin/nbt-sim install doom            # from the catalog, or a file: my-app-1.0.0.nbt
./bin/nbt-sim open doom               # starts it
./bin/nbt-sim ctl turn 2 push wait 1  # the controller
./bin/nbt-sim screenshot doom.png
./bin/nbt-sim log doom
./bin/nbt-sim leave                   # BACK held until it is gone
./bin/nbt-sim down
```

They work beside a window too. `--target`, or `NBT_SIM_TARGET`, chooses the unit; the three run side by side.
More: [docs/agents.md](docs/agents.md).

## Before a manager release

```sh
./bin/nbt-sim release-check                    # a build of ../manager's HEAD, every unit
./bin/nbt-sim release-check --record           # the same, written into ../manager: its release needs it
./bin/nbt-sim release-check --record --again <out>   # only what failed in that check, several times
./bin/nbt-sim release-check --version 0.51.1   # a published release
./bin/nbt-sim release-check --targets evo --no-apps --evo-release manager.nbtr
```

On every unit side by side, about 20 minutes:

1. **Manager**: installed, opened from iDrive's menu, controlled, closed.
2. **Self test**: the manager's own, started from the phone and answered with the controller.
3. **Applications**: every one in the public catalog is installed from the phone, opened, left
   with BACK. It must keep running, leave processor time to the rest of the unit, be heard if it
   plays (NBT EVO: through an audio connection, as in a car) and give the driver's music back.
   One is left for iDrive with MENU and must come back when asked, and only then; on NBT EVO, a
   finger on one that does not take the touch screen must not move iDrive behind it, and a
   number key reaches iDrive only over one that leaves them to it; Android Auto gets the screen,
   the touch and the knob at once over iDrive's welcome screen and its options panel, and
   iDrive's own handover over the panel. Reverse gear,
   telephone calls and spoken prompts come over one, which must come back from each with its sound,
   and with its text on the instrument cluster (NBT EVO, EntryNav2). iDrive's language is
   changed in its settings, which the manager must follow, and the EntryNav2 shows the manager's
   pages in all thirteen languages: a text without room fails (`languages/index.html` has every
   picture). On NBT EVO and NBT the menu must outlive a unit that stands still for some seconds,
   and take the knob on a slow disk.
4. **64 applications** installed at once.
5. **Update**: the last stable manager (else the newest beta) with an application, settings, a theme,
   a language, a shortcut and a paired phone gets the new release from that phone. Everything must be
   there afterwards, and once iDrive has started again.

The report, logs and pictures are in `~/.cache/nbt-sim/release-check/<time>/`; the exit status is 0
when everything passed.

`--record` needs the simulator committed and on `origin/main`: the report and the record name its
commit, the digest of its known problems, and each step that passed only when done again with how
it failed at first. A step that left something out (`SKIPPED` or `NOT CHECKED` in its log) fails
then. The manager's release refuses such a step on NBT EVO unless it is explained.

**Known problems** of releases, applications' and the manager's, are in
[host/nbtsim/known-problems.json](host/nbtsim/known-problems.json): shown in the report, they do not
fail it. An entry covers one problem of one version, so anything new, or not fixed in the next
version, still fails.

Building a manager needs `QNX_ENV`, `QNX_SCREEN_LIBDIR` and `RHMI_LIBDIR` (and
`QNX_SCREEN_LIBDIR_X86`, `RHMI_LIBDIR_X86` for NBT, `NBT_TOOLCHAIN` for EntryNav2), as its own build does.

One application, or your own package:

```sh
python3 tools/app_sweep.py --only doom,gauges
python3 tools/app_sweep.py my-app-1.0.0-x86.nbt
python3 tools/app_sweep.py --target evo my-app-1.0.0.nbt
```

## Limits

- It is not a car: a release still needs one. Speed, glitches in the sound and how much
  processor time is left differ from a real unit.
- Reverse gear, telephone calls and spoken prompts are there (`nbt-sim ctl reverse on`), without a
  camera's picture or a voice.
- No engine computer or other units, camera, Bluetooth, radio or media player; a touch screen on
  NBT EVO only.
  iDrive's screens for them are empty.
- iDrive's colours and glows are approximate.
- My Vehicle has no range, driving information or vehicle status.
- NBT's iDrive shows the hour of its clock without the minutes, and BMW Services is empty.

## Tests

```sh
python3 tests/run_all.py                   # all of them, before a release of the simulator; 25 min
make test                                  # on the host, seconds
python3 tests/verify_window.py             # the window alone, no firmware, 6 s
python3 tests/verify_app.py                # a person at the window, every unit, 3 min
python3 tests/verify_use.py                # every command, every unit, 4 min
python3 tests/verify_installer.py          # the installer's window, every unit, 3 min; NBT_SIM_INSTALLER
python3 tools/soak.py --hours 4            # a manager opened, used and closed for hours: what goes wrong once in a hundred times
python3 tests/verify_nbt.py                # NBT, 75 s
python3 tests/verify_nbt_idrive.py         # NBT: iDrive, and a release in it, 3 min
python3 tests/verify_entrynav2.py          # EntryNav2, 80 s
python3 tests/verify_entrynav2_manager.py  # EntryNav2: a release in iDrive, 80 s
python3 tests/verify_boot.py               # NBT EVO: boot, network, disk, snapshots
python3 tests/verify_screen.py             # NBT EVO: the picture, the manager's menu
python3 tests/verify_idrive.py             # NBT EVO: iDrive and its sound, 5 min
python3 tests/verify_manager.py            # NBT EVO: a release in iDrive, 2 min
python3 tests/verify_start_guard.py        # NBT EVO: an iDrive that crashes at its start, 5 min
python3 tests/verify_setup.py              # this README from a fresh clone, 10 min
tests/verify_packages.sh                   # what setup.sh asks for, in clean Debian, Ubuntu, Fedora and Arch
```

The window tests need `xvfb` and `libxtst6`. GitHub runs those that need no firmware.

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
