<!-- SPDX-License-Identifier: MPL-2.0 -->
# For scripts and agents

Every command ends by itself, prints one result and returns 0 when it worked; what went wrong is on
stderr. Nothing needs a desktop. Set up first: [README](../README.md).

```sh
export NBT_SIM_TARGET=nbt      # evo, nbt or entrynav2; or --target on each command
nbt-sim up --headless -d       # a clean unit, ready when it returns: 1-2 s, the first time up to a minute
nbt-sim status                 # JSON: ready, the manager's version, ports, sockets
nbt-sim down
```

(`nbt-sim` is `./bin/nbt-sim`.)

| To | Command |
| --- | --- |
| choose the manager | `nbt-sim up --headless -d --release FILE` (or `none`); on a unit that runs: `nbt-sim install FILE.nbtr` |
| open the manager | `nbt-sim open` |
| install applications | `nbt-sim install FILE.nbt`, `nbt-sim install doom` (the catalog's); confirmed on the screen for you |
| start one, leave it | `nbt-sim open doom`, `nbt-sim leave` |
| see what is there | `nbt-sim apps` |
| use the controller | `nbt-sim ctl turn -1 push wait 2 tilt left back menu option hold back 2` |
| touch the screen (NBT EVO) | `nbt-sim ctl tap 700 270`, `nbt-sim ctl swipe 300 270 1100 270`: pixels of 1440 x 540 |
| put reverse gear, a call or a prompt over it | `nbt-sim ctl reverse on wait 5 reverse off`, `nbt-sim ctl call ring Anna`, `call accept`, `call end`, `guidance on`, `guidance off` (NBT EVO) |
| read the instrument cluster (NBT EVO, EntryNav2) | `nbt-sim ctl rpm 3000`, `nbt-sim log cluster`: RPM and gear, with HUD / KOMBI at G30 in the manager and Gauges' "RPM and gear in HUD" on |
| see the screen | `nbt-sim screenshot out.png` |
| read a log | `nbt-sim log doom`, or `manager`, `idrive`, `system`, `cluster`; `-n 50`: its end |
| run a command in the unit | `nbt-sim ssh "ls /var/opt"` |
| go back to a state | `nbt-sim snapshot save here`, later `nbt-sim snapshot load here` |

- **Wait** after the controller before a screenshot: iDrive animates for 1-2 s (`wait 2`).
- **MENU** goes to iDrive's main menu; in the main menu it opens an overview, and once more leaves it.
- **Several of one unit**: `--profile NAME` on each command, and `--ssh-port N` on `up`.
- **Clean each time**: `up` starts a unit without what was done before. `--keep` goes on with that disk.
- **NBT set up without `--psdzdata`** has no iDrive: `open` and `ctl menu` show the manager, and it closes itself after 2 minutes without a key.
- **EntryNav2** refuses the applications not released for it yet: "made for another head unit".
- **Your own manager build**: `tools/manager_gate.py` builds and signs one (kept for a day after its last build). A release signed with another key
  needs its `manager-public.pem` beside it.
- A whole check of an application (it stays up, is heard, gives the music back): `tools/app_sweep.py my-app.nbt`; `--ssh-port N` beside another one.
- An update from the release before, by phone, with everything an owner has, then the next ones as patches: `tests/verify_update.py --target nbt`.
- The manager's pages in every language, with pictures: `tools/app_sweep.py --target entrynav2 --only doom,gauges --languages`.
