<!-- SPDX-License-Identifier: MPL-2.0 -->
# NBTFoundry Simulator

Clean-room multi-target BMW **NBT EVO (`qnx6.5-armv7le`)** and **NBT (`qnx6.5-x86`)** QNX 6.5 simulator for pre-release testing of NBT Manager, plugins, iDrive modifications, and the Installer.

Licensed under **MPL-2.0**. This repository contains **zero** BMW binaries, PSdZData, QNX SDP binaries, or generated disk images/keys. `nbt-sim init` ingests your local firmware dump and QNX 6.5 SP1 toolchain into `~/.cache/nbt-sim/<target>/` outside this repository.

BMW, NBT and iDrive are trademarks of BMW AG; QNX is a trademark of BlackBerry Limited. This
project is not affiliated with or endorsed by either.

## Multi-Target Architecture

All host orchestration, QCOW2/CoW image generation, QMP snapshot management, SSH utilities, and shared QNX 6.5 guest tools (`guest/common/`) are parameterized by `--target evo | nbt` (default: `evo`):

- `host/nbtsim/targets/evo.py` — BMW NBT EVO (`HU_NBT2`, ARMv7 Cortex-A15, stock `qemu-system-arm -M virt,highmem=off`, `CACHE_NOP=1`, `pci-virt` + stock `devnp-e1000.so`, stock USB EHCI + `devb-umass` over real MBR-partitioned `qnx6` QCOW2, `ivshmem-plain,master=on`).
- `host/nbtsim/targets/nbt.py` — NBT (`HU_NBT`, Intel Atom x86, `qemu-system-i386 -M pc` under KVM, `startup-apic` started as a multiboot kernel, stock `pci-bios`, WAL/KD display stand-ins, 1280×480, writable `/var/opt/hmi/data/rw/Plugins`). See [NBT target](#original-nbt-target).

## As a desktop application

```sh
make host                       # the window's compositor (once, and after host/gpu changes)
./bin/nbt-sim install-desktop   # "NBT EVO simulator" and "NBT simulator" in the application menu
./bin/nbt-sim app               # or from a terminal (--target nbt, --release FILE|none, --keep)
```

One window shows the unit's screen. Evo with the full image starts the unit's iDrive with
the newest release in `~/.cache/nbt-sim/releases` installed (MENU > Media/Radio > App Manager);
without iDrive, or on NBT, the manager shows on its own. Each start is a clean unit.

| Keyboard / mouse | iDrive controller |
| --- | --- |
| Up / Down, wheel | turn |
| Enter, Space, left click | press |
| Left / Right, Shift+Up / Shift+Down | tilt |
| Backspace, Esc, right click | BACK |
| Home, M / O | MENU / OPTION |

Drop a release (`.nbtr`) on the window: installed as the installer does (Install, or Update
over one installed; a lower release sequence is refused as on a car), then iDrive starts again
with it. `tools/manager_gate.py --build-only` makes one from a manager checkout. On the
application package (`.nbt`) dropped on the window comes from a phone paired earlier, the
manager on the screen (NBT EVO: the full image, opened from iDrive's menu): confirm Install on
the screen (Up, Enter), then Open. Closing the window stops the
simulator. The unit's sound plays on the host's default output (NBT EVO's
full image; NBT through QEMU's PipeWire, PulseAudio or SDL output). The window runs
the guest on the host's clock, the gates count instructions (`NBT_SIM_ICOUNT`): under load a
counted clock runs slow, and sound with it. Needs X11 or XWayland. NBT's controller
needs the unit's `/opt/sys` files (below). Log of a menu start:
`~/.cache/nbt-sim/app-<target>.log`.

## What you need

None of these are in this repository; `nbt-sim init` reads them where they are.

| Input | Where `init` looks (option) | For |
| --- | --- | --- |
| QNX 6.5 SP1 toolchain (`env.sh`, `qcc`, `mkifs`) | `~/src/tools/qnx-6.5sp1-tools` (`--qnx-env`) | both targets |
| An NBT EVO firmware's `/opt` (and `/etc` for iDrive) | `~/src/reverse/opt` (`--opt`, `--etc`) | Evo |
| NBT's servicebroker and DSI libraries (`opt/sys`), for MOST and the controller: `tools/nbt_unit_opt.py <psdzdata>/swe <dir>` takes them from BMW's flash data | `~/src/reverse/nbt-original/opt` (`--opt`) | NBT |
| QEMU (`qemu-system-arm`, `qemu-system-i386`), SDL2, Mesa EGL/GLES 2, Python 3, `openssl` | the system | host |
| An x86 application package (`*-x86.nbt`, e.g. a release's `doom-<version>-x86.nbt`), for the application gate | `~/.cache/nbt-sim/apps` (`NBT_SIM_X86_APP`) | NBT |
| `arm-linux-gnueabihf-gcc` and what U-Boot's build needs (its `doc/build/gcc.rst`) | the system (`UBOOT_CROSS`) | Evo |

NBT EVO's boot pieces are built from the submodules (`git submodule update --init`):

- `third_party/u-boot`: U-Boot v2026.10 (GPL-2.0), `qemu_arm_defconfig`, as `u-boot.bin`.
- `third_party/bsp-qnx65-qemu-virt-a15`: the QNX 6.5 BSP for QEMU's `virt` board (Apache-2.0),
  as `startup-virt`, `libstartup.a` and `devc-serdebug`, with `guest/evo/bsp/virt.patch`
  (timer interrupt 27) and the RAM size `init` gives QEMU.

## Quick Start

```sh
# 1. Build guest binaries, IFS, uboot-env.bin, host keys, and golden base.qcow2
./bin/nbt-sim init --target evo --minimal-opt \
  --opt ~/src/reverse/opt \
  --qnx-env ~/src/tools/qnx-6.5sp1-tools
# NBT: no firmware dump needed (a skeleton /opt), about 3 s
./bin/nbt-sim init --target nbt --qnx-env ~/src/tools/qnx-6.5sp1-tools

# 2. Boot an ephemeral CoW overlay (base.qcow2 stays untouched)
./bin/nbt-sim up --target evo            # windowed SDL2/EGL when $DISPLAY is set
./bin/nbt-sim up --target evo --headless # offscreen Mesa surfaceless EGL
./bin/nbt-sim up --target evo --no-gpu   # skip host GPU compositor daemon

# 3. Inspect, screenshot, or connect over SSH
./bin/nbt-sim status
./bin/nbt-sim screenshot /tmp/panel.png  # PNG or BMP from host compositor
./bin/nbt-sim ssh "uname -s -n -p"

# 4. Instant QMP snapshots & clean reset
./bin/nbt-sim snapshot save clean-boot
./bin/nbt-sim snapshot load clean-boot
./bin/nbt-sim reset
./bin/nbt-sim down
```

`--minimal-opt` keeps what the manager and its tests need of `/opt` (16 s, 44 MB image). Without
it the whole dump is copied, less navigation and speech data (3 min, 1.1 GB image): what the
unit's own iDrive needs. The console of the provisioning boot is kept in
`~/.cache/nbt-sim/<target>/provision.log`.

Every command takes `--target`; the two targets run side by side (SSH on 2222 and 2223).

## Phase 1 Implementation & Verified Behavior

- **0-second automatic U-Boot boot (`uboot-env.bin`)**: sparse 64 MiB `pflash` unit 1 carrying a 256 KiB CRC32-protected U-Boot environment (`bootdelay=0`, direct `fatload virtio 0:1 0x40200000 ifs.bin; go 0x40200000`) — avoids `vvfat` `boot.scr.uimg` zero-size buffer errors and survives `appreset` reboots automatically.
- **`startup-virt` RAM (`1536 MB`) & `uname`**: `guest/evo/bsp/build.sh` builds the startup with the RAM size QEMU gets (`NBT_SIM_RAM_BYTES`). Stock `setconf MACHINE armle` populates `_CS_MACHINE` (omitted by `startup-virt`) so stock `uname -s/-n/-p/-a` works cleanly.
- **Clean-room `/dev/pci` (`pci-virt`) & stock QNX networking**: exposes QEMU `virt,highmem=off` ECAM (`0x3f000000`) and GIC INTx routing, unlocking unmodified `devnp-e1000.so` (`wm0`/`en0`), `lsm-qnet.so` (`/net/hu-omap` with built-in `ndp` resolver), `random -t -p` (`/dev/urandom`), `/etc/protocols`, and `inetd`/`sshd`.
- **Real `qnx6` QCOW2 provisioning & RO/RW remount**: QNX 6.5 SP1 Linux host `mkxfs` omits `qnx6`, so `nbt-sim init` runs a one-shot native QNX provisioning boot using stock `mkqnx6fs` and `/usr/bin/tar` over a staging USB drive (`snapshot=on`). Runtime `devb-umass ... qnx6 sync=optional` prevents `fs-qnx6.so` `EROFS` (`hardware lack of SYNC`), enabling authentic RO `/fs/sda0` at boot plus `mount -uw /net/hu-omap/fs/sda0` and `mount -ur`.
- **Real `servicebroker` + `starter-sim`**: unmodified `/opt/sys/bin/servicebroker -i1000 -t -f/etc/servicebroker.cfg` runs cleanly. Unmodified BMW `/opt/sys/bin/starter -c /opt/sys/etc/starter.cfg` boots and populates `/dev/starter/*`, but blocks `OPT_DEBUG`'s `inetd`/`qconn` on Interface 36 (`Pkg 51 NET` / `WAIT_VARIANT` waiting on missing OMAP5 hardware binaries such as `pci-omap543x`, `dev-i2c`, `devb-ahci-hbomap5`, `tiler`). Therefore clean-room `starter-sim` serves `/dev/starter/start` (`devctl 0x800c050f` / `0xc0080508`) and `OPT_DEBUG` activation by default until later phases add variant stubs.
- **`OnOffDSICommander appreset`**: clean-room binary syncs, remounts `/fs/sda0` RO, and emits a serial sentinel triggering QMP `system_reset` with automatic U-Boot re-entry.
- **Fast QMP snapshots & `ivshmem-plain`**: read-only `vvfat` (`fat:<dir>,format=raw,media=disk,readonly=on`) and `ivshmem-plain,master=on` enable sub-100 ms snapshots — measured in `tests/verify_phase1.py`: `savevm clean-boot` in **77.9 ms**, `loadvm clean-boot` in **38.9–42.0 ms**.

## Phase 2A Implementation & Verified Behavior

Generic across both `--target evo` (`qnx6.5-armv7le`) and future `--target nbt` (`qnx6.5-x86`), residing in `common/`, `guest/common/`, and `host/`:

- **Shared `ivshmem-plain` GPU protocol (`common/sim_gpu_proto.h`)**: maps fixed-width `SimGpuHeader` (`0x00001000`), 4 × 3.5 MiB CPU surface slots (`0x00010000`), and a 16 MiB SDK-compatible GLES 2.0 wire arena (`0x01000000`) inside the 32 MiB BAR2 region while leaving `[0..4 KiB)` untouched for Phase 1 `ivshmem-probe`. Mailbox sequence handling checks `req_seq != ack_seq` so guest reboots and QMP `loadvm` stay synchronized with the live host daemon.
- **Guest display server & `LayerManagerControl` shadow (`sim-screen`, `sim-lmc`)**: `/dev/sim-screen` owns BAR2, serializes guest clients via a mutex, publishes standby surface `256` (`1440×540` BGRX pattern), and shadows `/opt/sys/bin/LayerManagerControl` → `/proc/boot/sim-lmc` via `pathmgr_symlink` (unless `NBT_REAL_LAYERMGR=1`). Degrades gracefully without blocking when `host_ready != SIM_GPU_HOST_MAGIC`. Supports `get screen 0`, `get layer`, `get surface`, `set layer 0x80000000 render order`, `set surface visibility/source/destination`, and `dump surface <id> to <path.bmp>`.
- **Clean-room QNX display & GLES 2.0 libraries (`libscreen.so.1`, `libEGL.so.1`, `libGLESv2.so.1`, `gl-smoke`)**: `libscreen.so.1` exports 24 QNX Screen 6.5 functions backed by `/dev/shmem/sim-surf-*` buffers; `tools/gen_gles2_exports.py` generates all 142 Khronos GLES 2.0 exports directly from `../sdk/tools/` and `gl.xml` (reusing `sdk/guest/gl_stream.c`, zero SDK edits); `libEGL.so.1` exposes 29 EGL 1.4 entry points with RGBA8888/RGBX8888 ES2 configs. `gl-smoke` renders an orange quad on dark navy onto surface `1291` and verifies `glReadPixels`.
- **Host GPU executor & Layer `0x80000000` compositor (`host/gpu/sim_gpu.c`, `host/nbtsim/gpu.py`)**: reuses `sdk/runner/gl_runner.c` inside per-surface shared `EGLContext`s backed by offscreen FBOs (`fb == 0` redirected to active surface FBO). Supports headless Mesa `EGL_PLATFORM_SURFACELESS_MESA` and windowed SDL2/X11 EGL, composites Layer `0x80000000` back-to-front (BGR→RGB swizzle + Y-flip for CPU surfaces only, straight alpha blending for `RGBA8888`), and serves JSON `status`, `screenshot` (atomic PNG/BMP via `zlib`), and `quit` over `--ctrl`.
- **`nbt-runner` & `/opt/hmi/otf` readiness**: `qcow2.py` minimal `/opt` preset now includes `hmi/otf/` (`libBMWOTFapi.so.3`) and `LD_LIBRARY_PATH` includes `/opt/hmi/otf`. Verified real `dev148` `slots/0/runner` loads `libscreen.so.1`, `libEGL.so.1`, `libGLESv2.so.1`, `libsocket.so.3`, `libm.so.2`, `libstdc++.so.6`, and `libc.so.3` with zero missing libs/symbols.
- **Measured Phase 2A results (`tests/verify_phase2a.py` — 5/5 gates, 23 s)**:
  1. `LayerManagerControl` shadow + standby surface `256` BMP (`3,110,454` bytes) + host PNG valid.
  2. `gl-smoke --show --hold 5`: guest `glReadPixels` (`r=255 g=115 b=13 corner=10,20,51`) matches host compositor PNG bit-for-bit on AMD RadeonSI; clean unbind of `1291` on exit.
  3. Real unmodified ARMv7 NBT Manager (`NBT_SIM_EVO_RELEASE`, else the newest release in `~/.cache/nbt-sim/releases`) binds `1290`, accepts the plugin's focus signal (`1 show` → `/dev/shmem/nbt-manager-hmi`), shows its LVGL UI, takes the controller from `sim-most` (a press on the gear opens Settings, BACK closes it, turns step down), and `2 aside` restores `256(0x100)`.
  4. Real `slots/0/runner` dynamic linkage passes cleanly with zero missing libraries/symbols (`/opt/hmi/otf/libBMWOTFapi.so.3` present).
  5. QMP snapshots with `nbt-sim-gpu` live: `savevm phase2a-clean` in **89.2 ms**, `loadvm phase2a-clean` in **45.1 ms**, and `gl-smoke` passes again afterward.

## Phase 2B (in progress): the unit's own iDrive

`HmiMain3D` from the dump runs unmodified: all 59 objects of its library closure load, it reads
the unit's coding defaults and SOME/IP configuration, sets up its layers through the LayerManager
client, makes its window on surface 256, gets a GLES 2 context and starts its render device,
becomes a client of the MOST service (`sim-most`), reads the car's coding (`sim-coding`),
gets the car's power mode from it, starts its
applications, stays in its main loop and draws its ID6 main menu (Media/Radio, ConnectedDrive,
My Vehicle, with their texts in the coded language) with shaders the simulator makes from the
unit's shader binaries, and follows the controller (`sim-most ctl turn 1`, `push`, `key back`).
With NBT Manager installed it loads the manager's plugin and, through `sim-hmi`, its capture shim
(the environment file the set-up names in `starter.cfg`), lists "App Manager" in Media/Radio and
opens the manager from there: the manager shows over iDrive, takes the controller through the
shim and gives the list back on BACK (`tests/verify_manager.py`, the pre-release gate).
Colours and effects are approximate (glows, highlights).

```sh
./bin/nbt-sim init --target evo --cache-root ~/.cache/nbt-sim-full \
  --opt ~/src/reverse/opt --etc ~/src/reverse/etc --qnx-env ~/src/tools/qnx-6.5sp1-tools
NBT_SIM_CACHE=~/.cache/nbt-sim-full python3 tests/verify_phase2b.py   # about 5 min
NBT_SIM_CACHE=~/.cache/nbt-sim-full python3 tests/verify_manager.py    # a release in iDrive
python3 tools/manager_gate.py      # the same on a build of ../manager (QNX_ENV ...)
./bin/nbt-sim ssh "(exec </dev/null >/tmp/hmi.log 2>&1; sim-hmi) &"   # by hand; it stays
./bin/nbt-sim ssh "cat /tmp/hmi-trace.log"                            # what iDrive said
```

After a change to the guest programs only, `init --skip-qcow2` rebuilds the boot image in seconds
and keeps the 1.1 GB disk.

- `--etc`: the unit's `/etc` (SOME/IP, DSI, `system/config`), kept on the disk as `/unit-etc` and
  linked into `/etc` at boot where the simulator has no file of its own. Accounts and SSH keys
  are never taken.
- `guest/evo/hmi/`: stand-ins for the five libraries no `/opt` holds. Of their 21 imported
  symbols: `main` (OpenKODE: `libKD.so.1` owns it and calls `kdMain`), the heartbeat probe, TI's
  codec engine (never opens), TILER, and nine QNX Screen pixmap calls (in `libscreen`).
- **LayerManager** (`libilmclient.c` → `libilmClient.gpp.so.1`): the GENIVI IVI LayerManagement
  client interface in front of the unit's own library, served by `sim-screen` (`DCMD_SIM_ILM`)
  instead of `LayerManagerService`. `sim-screen` keeps the layers (iDrive orders 98 on the
  display), each layer's surfaces and the display's layer order, all front first as
  `LayerManagerControl` lists them, and flattens them into the one order the host compositor
  draws. The 27 calls iDrive imports are served; the other 72 answer "not implemented". Each
  call is in the system log (`[sim-ilm]`). `ilm-smoke` checks it (20 checks, in the Phase 2A gate).
- **EGL**: configurations with 24-bit depth and 8-bit stencil (iDrive asks for 24); the host
  framebuffers use packed depth-stencil when the host has it.
- **Trace** (`libhmitrace.c`, preloaded by `sim-hmi`; `NBT_SIM_HMI_TRACE=0` to leave it out):
  `/tmp/hmi-trace.log` holds iDrive's own trace (on a unit it goes to the trace agent,
  `/dev/BMWOTFagent`), the files it asked for and did not get, its window and EGL set-up, a crash
  report (registers, code addresses on the stack) and how it ended.
  `NBT_SIM_HMI_TRACE_MASK=0xff` turns every trace level on; `NBT_SIM_HMI_TRACE_STACK=<text>`
  adds the code addresses on the stack after each trace line holding the text (who wrote it).
  `/tmp/hmi-context` holds only the last "GraphicalContext: StateID=…, FocusIndex=…" line: where
  iDrive's focus is.
- All of it sits in `/proc/boot/hmi`, off the loader's path, and `sim-hmi` puts that folder first
  for iDrive alone: with `libKD.so.1` loadable, the wrappers the unit preloads (`libKD_X`,
  `libEGL_X`, `libGLESv2_X_FORWARD`) load into every process started with the HMI's environment,
  the manager's included.
- **MOST service** (`guest/common/sim_most.c` → `sim-most`, started at boot; NBT's below):
  `MOSTSubSystem.DSYSMOSTServer` 4.5, the service iDrive waits for and NBT Manager takes its
  controller input from. It runs on the unit's own DSI library, loaded from `/opt/sys/lib` at
  run time, and registers at the unit's servicebroker. No ring exists, so it is the ring: client
  ids, the registry of the FBlocks the clients announce, and each message passed to the clients
  registered for its FBlock (a command to those that hold it, a report to those that control
  it). Log: `/tmp/sim-most.log`. By hand: `sim-most ctl status`,
  `sim-most ctl send <src> <dst> <fblock> <inst> <function> <op> [<bytes>...]` (hex; a message
  from the ring), `ctl node <address> <fblock> <inst>` (a ring node's FBlock in the registry),
  `ctl comm <state>`, `ctl quiet 1`. The car is ring node 0101 holding values (an FBlock's
  function with its status bytes): it answers a Get and a notification request, and
  `ctl set <fblock> <inst> <function> [<bytes>...]` changes one and reports it. At start it
  holds the power mode "full on" (`D1.02` function `434` = `63`, `430` = `03`): iDrive restores its settings
  only once the car is on, its language among them, and draws no text before
  (`sim-most ctl set d1 02 434 0`: off). It also reports the display as there (`D1.02`
  function `432` = `01`): without it iDrive leaves its picture as it is and a key only asks
  for the display. The terminal is 15 (Vehicle `05.00` TerminalStatus `21F` = `0A 00 00`): with
  none My Vehicle's screens say "Function currently not available". The controller is a value of the car too (FBlock E5.03; iDrive and the manager both read it):
  `sim-most ctl turn 2`, `turn -1`, `push`, `tilt up|down|left|right`, `key menu|back|option`
  (`key back down`, then `key back up`: held between). A client registering the controller
  gets the knob's position (its base for counting turns), as the manager's GUI in a car has
  heard it before it is shown.
  The instrument cluster (KombiInterface `E0.00`) gives iDrive the time of day (`515`
  ShowTimeDate, from the guest's clock, again each minute; iDrive coded "no automatic time"
  shows the cluster's) and the trip computer's averages (`509`: 7.4 l/100 km, 48.5 km/h on the
  My Vehicle tile and in the On-board computer). A time set by hand (`ctl set e0 00 515 ...`) stays.
  The car stands still (Vehicle `05.00` CarSpeed `221` = `00 00`, 1/64 km/h) at 20 °C outside
  (Climate `71.00` TemperatureExterior `256` = `78`, half degrees from -40): iDrive's car data
  `driving.speedActual` and `sensors.temperatureExterior`, which applications and the self test read.
- **Sound** (`guest/evo/sim_ioamp.c`, `sim-ioamp`): the audio router's stand-in serves
  `/dev/io-amp/<input>` to the unit's own A2I client library, unmodified: the unit's
  `dev-libasound` (started at boot as in the car, `-x input_stereo_3`), so every libasound
  program, and the manager's native audio (`input_stereo_0`) play into it. Inputs are mixed
  at 44100 Hz stereo, buffers handed back as they play, into a ring in the ivshmem BAR
  (`common/sim_audio_proto.h`); `nbt-sim-gpu` plays it in a window (`--audio on|off`,
  `NBT_SIM_AUDIO`) and counts it (control command `audio`). `sim-ioamp status` lists the open
  inputs; `audio-smoke [s] [Hz]` plays a sine through libasound. Every input is heard, whatever
  the car's audio connections.
  Messages leave on a thread of their own: a client's thread that takes them also sends its
  requests, and a server that sent from the thread receiving those would stop both.
- **Shaders** (`guest/common/gles_shader_binary.c`, in `libGLESv2.so.1`): the unit holds its
  shaders only as binaries for its own GPU (PowerVR SGX, 1422 of them, no source). A binary
  names its attributes, uniforms and varyings, so `glShaderBinary` keeps that interface and
  `glLinkProgram` gives the host GLSL: a replacement written for that binary if one exists
  (`<hash>.glsl` in `$NBT_SIM_SHADER_DIR`, default `/tmp/shaders`, then `/proc/boot/hmi/shaders`),
  else a shader made from the interface alone (position through the matrices it names, its
  first texture, what it calls colour and opacity; a shape with neither picture nor colour
  known is not drawn; the 3D cars are lit from their normals and named lights, lists fade at
  their ends). The machine code is never read. `guest/evo/hmi/shaders/` holds the
  replacements the image ships (the whole folder): text (the glyph picture's value is the
  coverage); the cursor's vertex stages, whose 64 x 60 mesh `size_x`/`size_z` stretch over the
  item; the cursor, background, tile and list materials, whose pictures pack masks in their
  channels (one channel is the shape, the colour comes from the `CO*` uniform); popups,
  scroll bars, and the car's shadow, badge and lamps.
  `/tmp/sim-shaders.log` lists each program; `NBT_SIM_SHADER_DUMP=1` writes the made sources to
  `/tmp/shaders-gen/` to start a replacement from. `tools/shd_info.py index|show|find` names
  the binaries of a dump by hash and prints their interfaces.
- **Draw log** (`guest/common/gles_stats.c`, in `libGLESv2.so.1`): with `NBT_SIM_GL_STATS=1`
  a program writes `/tmp/sim-gl.<pid>.log` as it presents frames (once a second at most): per
  GL program its draw calls and vertices, the blend state, the textures of units 0-3 with format
  and size, the last values of its uniforms and the extents of its float attributes taken
  from buffers (`a_Position: x 0..64 ...`, the size of a mesh). For "is it drawn at all, in which colour".
  Its first lines count the round trips to the host (time, command bytes) and the calls that
  wait for an answer, by name: what makes a program slow here.
- **Clock** (`guest/evo/sim_rtc.c` → `sim-rtc`, at boot): QNX does not read the RTC of QEMU's
  `virt` machine and started in 1970. QEMU starts with the host's local time in it
  (`-rtc base=localtime`) and `sim-rtc` sets the guest's clock from it; the guest has no time
  zone, so its time of day is the host's.
- **Speed**: the unit's software times things (the manager gives iDrive 3 s for a focus
  event), so the emulated unit must keep time and not be needlessly slow.
  - The timer runs at 12 MHz as the QNX startup counts it (`-cpu cortex-a15,cntfrq=12000000`);
    QEMU's 62.5 MHz made the guest's clock 5.2 times too fast.
  - `-icount shift=0,sleep=on`: while busy, the guest's clock follows the instructions it runs,
    so a slow emulated CPU does not look slow to time-outs; idle, it follows the host's
    (`NBT_SIM_ICOUNT=off`: always the host's; `NBT_SIM_ICOUNT=<shift>` another rate).
  - `devb-umass` caches 64 MB (was 4 MB): the manager's release check read the USB disk anew
    each time (9 s; 0.4 s on the unit).
  - iDrive asks for the GL error after nearly every call, about 800 round trips a frame: `sim-hmi`
    sets `NBT_SIM_GL_ERRORS=0` and `glGetError` answers "no error" in the guest (`=1`: ask the
    host). `sim-screen` keeps each client's command arena mapped instead of mapping 16 MB a call.
    iDrive draws about 45 frames a second while a list moves (was 0.4).
- **Coding** (`guest/evo/sim_coding.c` → `sim-coding`, `guest/evo/coding.conf`): iDrive reads
  the car's coding from the shared memory object `/sysetpage` at its start; without it there
  is no main menu. `sim-coding make` writes the page at boot. The repository holds only the
  chosen values by name (`coding.conf`: a G30 with the 1440x540 touch screen, iDrive 6, BMW
  Apps coded); each function's block, byte and mask and the blocks' base content are read
  from the unit's own `libhmicoding.so` when it runs. To try another car:
  `sim-coding set HMI_BRAND=mini REMOTE_HMI=nicht_aktiv`, then start iDrive;
  `sim-coding show [text]` the page's values, `list [text]` the 1364 functions,
  `values NAME` what a function can be.
- When iDrive ends, the standby picture takes surface 256 back.
- iDrive takes about 100 s to reach its first trace line under emulation.
- The Evo kernel runs with `-mL` (a program is in memory whole when it starts): paged in
  from the USB disk on first use, a coded iDrive stopped the guest for good in most runs
  (the pager waiting for the disk driver, the disk driver for a page).

## NBT target

`--target nbt`: QNX 6.5 SP1 x86 under KVM (TCG without `/dev/kvm`), SSH up 3 s after QEMU starts.
It runs the published x86 manager release unmodified; nothing of it has run on a unit yet, so the
display side below is the manager's own reading of the firmware, not a capture from a car.

- **Boot**: `mkifs` image with a multiboot header in front (`host/nbtsim/multiboot.py`), loaded
  by `-kernel`. No IPL, GRUB or U-Boot.
- **Shared with Evo**: host tools, disk and snapshot handling, `boot.sh`, `sim-screen`,
  `starter-sim`, `OnOffDSICommander`, the compositor. The boot image is a target head and tail
  around `guest/common/image.body.in`.
- **Unit facts the installer probes**: `uname -n` `hu-intel`, `uname -p` `x86`,
  `/opt/hmi/data/ro/Plugins`, `nbt_version.txt` `NBT_…`, plugin folder
  `/var/opt/hmi/data/rw/Plugins` writable without a remount.
- **Display** (`guest/nbt/`): `sim-screen` in WAL mode keeps WalServer's window table (id, z,
  visible; lower z in front), attaches `/dev/WAL`, writes WalServer's notices to the system log
  and shadows `/opt/sys/bin/WalControl` (`info`, `zorder <id> <z>`, `<id> visible 0|1`).
  `/lib/libKD.so`, `libEGL.so` (with `EGL_KHR_lock_surface`) and `libGLESv2_CM.so` give the
  manager its KD window. Details and the test controls: [guest/nbt/README.md](guest/nbt/README.md).
- **MOST service** (`sim-most`, with the unit's `opt/sys` from `--opt`): the unit's servicebroker
  and `libsys_dsi_base.so.2`, serving `MOSTSubSystemIntel.DSYSMOSTServer` 4.4. The controller is
  the older CentralControlSystem (`E5.01`): turns in `C10` (the knob's position, sent once as
  the base when a client registers the controller), keys in `C20`. Same `sim-most ctl` commands
  as Evo; the window's keys drive it. Without the unit's files no MOST service starts.
- **Sound**: QEMU's AC'97 card with the SDK's `io-audio -d i8x0`, as the unit's `io-audio`
  serves `libasound.so.2` programs (`/dev/snd/pcmPreferredp`). Headless the card writes
  `<run dir>/sound.wav`; in a window it plays on the host (`NBT_SIM_AUDIO=off`: none,
  `NBT_SIM_AUDIODEV`: QEMU's back end). `audio-smoke [s] [Hz]` plays a sine.
- **Phone**: iDrive's Wi-Fi access point `uap0` (172.16.222.1) is a second card, its port
  8080 forwarded to the host (`SimSupervisor.phone_port`: the SSH port + 6000, 8223 by
  default). `host/nbtsim/phone.py` is a phone paired earlier (its trust record written in the
  guest) speaking the manager's signed phone protocol: it uploads packages, reads the apps and
  their logs; Install and Open are pressed with the controller, as in a car.
- **Applications**: they draw through the same KD/EGL stand-ins as the manager (SDK 0.23.0
  and later: by the CPU, no GL) and play through `io-audio`.
- **Packet filter**: io-pkt's `pf` (`lsm-pf-v6.so`, `pfctl`), an open ruleset, as the unit
  has one: the manager opens its phone and application ports in it (both targets).
- **Not there yet**: the unit's iDrive (`HmiMain`) and its plugin loader. Android Auto, which
  holds iDrive itself, is not stopped by the forced escape (BACK held 5 s): no plugin hold.

Measured by `tests/verify_nbt.py` (14 gates, 86 checks, manager 0.51.0, Doom 1.4.0 x86):

1. SSH closed until `OPT_DEBUG` runs.
2. Boot, the installer's probes, the unit's folders.
3. Shared memory to the host.
4. Sound: `audio-smoke` through `io-audio`, the tone in QEMU's WAV.
5. Snapshots: `savevm` 70 ms, `loadvm` 36 ms.
6. The x86 release installed as the installer does (`INSTALLED`, `REFRESHED`); the Evo release refused.
7. `--display-probe`: red by `glClear`, a gradient through the locked surface, seen on the host.
8. The manager's menu at 1280×480 after the plugin's focus signal, one z in front of iDrive.
9. The controller through the MOST service: the manager registers `E5.01`; turns, a press and BACK reach it.
10. A camera window hides the manager and it comes back; it follows iDrive's z; hidden when no z is left.
11. A refused lock and a swap that never returns: `DISPLAY failed`, the GUI restarted without a window, `--display-retry`.
12. `nbt-runner` asks for the unit's Screen libraries (SDK before 0.23.0) or needs none; it starts.
13. An x86 application from the phone: uploaded, Install and Open with the controller, its window
    in front of iDrive, its picture, its sound, its log read back.
14. `appreset` restart keeps the install; snapshot reset returns to stock.

On NBT EVO the phone reaches the manager on the Wi-Fi Direct group `wfd0` (172.16.222.1), a
second card forwarded the same way; the manager takes the controller only through its shim
in iDrive, so applications need the full image.

## Every application

`tools/app_sweep.py` installs each application on one clean unit from the phone, opens it with
the controller, leaves it running `--seconds` (15), takes its picture, sound, log and crash
reports, times a fixed piece of work at priority 10 (below applications and iDrive: "starved"
when an application keeps the CPU), then leaves it with BACK (held until it goes, at most the 5 s
of the forced escape).
Without packages: the newest release of every application in the public catalog for the
target, downloaded (SHA-256 checked) to `~/.cache/nbt-sim/apps/catalog`. Report and pictures
in `~/.cache/nbt-sim/sweep/<time>/`; exit 0 when every application installed, started, ran and
starved nothing. An application still running after the forced escape (Android Auto, which holds
iDrive itself) is ended from the shell so the next starts clean ("ended by the sweep"); a row
that fails keeps the unit's threads (`<app>.threads.txt`). The sweep's own SSH runs at priority
30 for the probe.

```sh
python3 tools/app_sweep.py                       # NBT, 9 apps in 4.5 min
python3 tools/app_sweep.py --target evo --cache-root ~/.cache/nbt-sim-full   # iDrive, ~20 min
python3 tools/app_sweep.py --only doom,gauges --release nbt-manager-0.51.0-x86.nbtr
python3 tools/app_sweep.py my-app-1.0.0-x86.nbt
python3 tools/app_sweep.py --self-test --no-apps  # the manager's self test alone
python3 tools/app_sweep.py --only doom --fill 64  # then 64 installed (copies): the menu's cost with them
```

`--self-test` first runs the manager's self test (Settings > Self test) on the clean unit, as a
driver with the phone app's Self test panel open does: the phone starts it and answers each test
application's page, the controller presses Continue, turns and pushes for the module and answers
Yes to both questions. The kept report (`GET /v1/selftest`) goes to `selftest.txt` and
`selftest.md`; every check must pass except what the simulator cannot give (no engine computer
or other units for diagnostics, no touch screen, emulation's gaps in the sound: `SIMULATOR` in
`host/nbtsim/selftest.py`; on the NBT, whose release has no test applications, also what
nothing ran leaves out), and the tone must be heard when they ran.

## Before a manager release

```sh
./bin/nbt-sim release-check                    # a build of ../manager's HEAD, both units
./bin/nbt-sim release-check --version 0.51.1   # a published release
./bin/nbt-sim release-check --targets evo --no-apps --evo-release manager.nbtr
```

For NBT EVO and NBT, side by side: the manager gate (`tests/verify_manager.py`,
`tests/verify_nbt.py`), then the sweep with the self test on a clean unit. Building needs
`QNX_ENV`, `QNX_SCREEN_LIBDIR`, `RHMI_LIBDIR` (and `QNX_SCREEN_LIBDIR_X86`,
`RHMI_LIBDIR_X86` for NBT), as `tools/manager_gate.py`. NBT EVO needs the full image
(`--evo-cache`, default `~/.cache/nbt-sim-full`). One report,
the steps' logs and pictures in `~/.cache/nbt-sim/release-check/<time>/`; exit 0 when every
step passed.

## Tests

```sh
# Pure host unit tests (21, including GpuDaemon IPC, window input, the sound ring, the phone card and CLI flags)
python3 -m unittest discover -s tests -p 'test_*.py' -v

# Live QEMU Phase 1 verification gates (9/9, 28 s)
python3 tests/verify_phase1.py

# Live QEMU Phase 2A GPU + Manager UI verification gates (5/5, 35 checks, 40 s)
NBT_SIM_SAVE_SHOTS=build/shots python3 tests/verify_phase2a.py

# Phase 2B gate (the unit's iDrive and sound, 40 checks, 3 min; needs the full image above)
NBT_SIM_CACHE=~/.cache/nbt-sim-full python3 tests/verify_phase2b.py

# Before a manager release: the release in iDrive, opened from its menu with the controller
# (full image; NBT_SIM_EVO_RELEASE, else the newest ~/.cache/nbt-sim/releases/nbt-manager-<version>.nbtr)
NBT_SIM_CACHE=~/.cache/nbt-sim-full python3 tests/verify_manager.py
# The same on a build of ../manager's HEAD (the commit to tag): built as the release workflow
# does, signed with the manager key, in ~/.cache/nbt-sim/manager-build/<commit>[-x86]/; 2 min
# after the first build. --release FILE gates a release, --build-only builds one.
QNX_ENV=... QNX_SCREEN_LIBDIR=... RHMI_LIBDIR=... python3 tools/manager_gate.py
# NBT's release of it, through tests/verify_nbt.py (under the QEMU lock)
QNX_ENV=... QNX_SCREEN_LIBDIR_X86=... RHMI_LIBDIR_X86=... python3 tools/manager_gate.py --target nbt

# NBT gates (14/14, 75 s); releases from NBT_SIM_X86_RELEASE and NBT_SIM_EVO_RELEASE,
# else ~/.cache/nbt-sim/releases/nbt-manager-<version>[-x86].nbtr; the application from
# NBT_SIM_X86_APP, else the newest ~/.cache/nbt-sim/apps/*-x86.nbt
NBT_SIM_SAVE_SHOTS=build/shots python3 tests/verify_nbt.py
```
