<!-- SPDX-License-Identifier: MPL-2.0 -->
# How it works

What stands in for the head unit, and how to look inside. Setting up and using the
simulator: [README](../README.md).

## NBT EVO and NBT

- **Machine**: QEMU with a disk made from your firmware's `/opt`. Each start is a copy-on-write
  overlay; the image stays as it was made. A snapshot takes under a second (`nbt-sim snapshot`,
  `host/nbtsim/snapshot.py`): QEMU's, and beside it what the unit has in the PC's graphics driver
  (`host/gpu/gl_snapshot.c`: textures, buffers, programs and framebuffers, made again under the
  names the unit knows; the driver needs OpenGL ES 3.1). `nbt-sim up --snapshot <name>` begins a
  session with one. It is the profile's: `--fresh` and a new image drop it.
- **The window's fast start** (`host/nbtsim/ready.py`): the first start saves a snapshot once the
  screen is up and still, the next ones load it and set the unit's clock (`sim-most ctl clock`). A
  note beside it names the release, the image, QEMU's version and command, and the compositor;
  with any other, or when it does not load, the unit boots.
- **Unmodified**: the QNX kernel, drivers and tools of your toolchain, the unit's servicebroker
  and libraries, NBT Manager and the applications, and iDrive itself.
- **Boot** (`guest/common/boot.sh.in`): network, USB disk, the stand-ins below, then SSH as the
  unit's `OPT_DEBUG` starts it.
- **`starter-sim`** serves `/dev/starter/start` and `OPT_DEBUG`: the unit's own starter waits for
  hardware that is not there. `OnOffDSICommander appreset` restarts the machine.
- **Picture**: programs draw through clean-room `libscreen`, `libEGL` and `libGLESv2`, whose
  GL calls travel through shared memory (ivshmem, `common/sim_gpu_proto.h`) to `nbt-sim-gpu`,
  which runs them on the host's GPU, puts the surfaces together in the unit's layer order and
  shows them in a window or offscreen. `sim-screen` is the display server;
  `gl-smoke` a test picture.
- **Phone**: a second network card is the unit's Wi-Fi (172.16.222.1), its port 8080 forwarded
  to the host (the SSH port + 6000; 8081, from which a phone opens the manager, + 7000). `host/nbtsim/phone.py` is a phone paired earlier, speaking
  the manager's signed protocol; Install and Open are pressed with the controller, as in a car.

## NBT EVO

`HU_NBT2`, ARMv7: `qemu-system-arm -M virt`, started by U-Boot. PCI is served by the clean-room
`pci-virt`. iDrive (`HmiMain3D`) starts with `sim-hmi`, which loads what NBT Manager's set-up
names in `starter.cfg`: its plugin and capture shim. It takes about 100 s to start.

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
  call is in the system log (`[sim-ilm]`). `ilm-smoke` checks it (20 checks, in `tests/verify_screen.py`).
- **EGL**: configurations with 24-bit depth and 8-bit stencil (iDrive asks for 24); the host
  framebuffers use packed depth-stencil when the host has it.
  `nbt-sim-gpu` copies a window when its frame is finished (`eglSwapBuffers`) and draws the panel
  from that copy: what the guest is drawing never shows, in the window or in a screenshot.
- **Trace** (`guest/common/libhmitrace.c`, on both units; preloaded by `sim-hmi`; `NBT_SIM_HMI_TRACE=0` to leave it out):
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
  it). Log: `/dev/shmem/sim-most.log`. By hand: `sim-most ctl status`,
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
  (`key back down`, then `key back up`: held between; `push down`, `push up` too). A client registering the controller
  gets the knob's position (its base for counting turns), as the manager's GUI in a car has
  heard it before it is shown.
  The instrument cluster (KombiInterface `E0.00`) gives iDrive the time of day (`515`
  ShowTimeDate, from the guest's clock, again each minute; iDrive coded "no automatic time"
  shows the cluster's) and the trip computer's averages (`509`: 7.4 l/100 km, 48.5 km/h on the
  My Vehicle tile and in the On-board computer). A time set by hand (`ctl set e0 00 515 ...`) stays.
  The car stands still (Vehicle `05.00` CarSpeed2 `621` = `00 00`, 1/64 km/h) in park (GearBox
  `228` = `03`; 1 neutral, 2 reverse, from 4 forward) at 20 °C outside (Climate `71.00`
  TemperatureExterior `256` = `78`, half degrees from -40): iDrive's car data
  `driving.speedActual`, `driving.gear` and `sensors.temperatureExterior`, which NBT Manager,
  applications and the self test read. `ctl set 05 00 621 19 00` drives at 100 km/h: the manager
  then opens for no phone. `ctl rpm 3000` is the engine's speed (EngineSpeed2 `CD0`, in quarters:
  `engine.RPMSpeed`); none until it is given.
  What a car puts over an application (`guest/common/car_model.h`; every unit): `ctl reverse on|off`
  is reverse gear, and the parking computer asks for iDrive's parking screen (`C0.03`; no camera, so
  the car and its distances). `ctl call ring [<name>]`, `accept`, `end` is a telephone call (`50.02`):
  iDrive's own screens, which answer it too. `ctl guidance on|off` is a spoken prompt over the music
  (NBT EVO: a connection of the class iDrive lowers the music for).
  Messages leave on a thread of their own: a client's thread that takes them also sends its
  requests, and a server that sent from the thread receiving those would stop both.
  The unit's own Wi-Fi for phones (WifiDirect `A0.03`) is up as `DIRECT-NBT-SIM`: the manager
  makes its pairing code from it.
- **Instrument cluster and head-up display** (`guest/common/sim_kombi.c`, `sim-kombi`; NBT EVO and
  EntryNav2): the cluster of a car that takes its route guidance over the network (SOME/IP, TCP
  160.48.199.96:30502, service `B006`), where the manager writes RPM and gear for applications
  (its setting HUD / KOMBI at G30, and Gauges' "RPM and gear in HUD" on). What the driver would read: `nbt-sim log cluster`. Like a car's,
  it shows a new guidance only when the last was ended whole. There is no navigation computer to say
  "no guidance", which the manager waits for: `sim-kombi` says it in iDrive's place, in the car data
  file the manager reads.
- **Touch screen**: `ctl tap`, `ctl swipe` and Ctrl + click in the window become the touch
  controller's own UDP datagrams (from 160.48.199.115, an address the unit has as well, to port
  30567): iDrive, the manager and applications read them as in a car.
- **Sound** (`guest/evo/sim_ioamp.c`, `sim-ioamp`): the audio router's stand-in serves
  `/dev/io-amp/<input>` to the unit's own A2I client library, unmodified: the unit's
  `dev-libasound` (started at boot as in the car, `-x input_stereo_3`), so every libasound
  program, and the manager's native audio (`input_stereo_0`) play into it. Inputs are mixed
  at 44100 Hz stereo, buffers handed back as they play, into a ring in the ivshmem BAR
  (`common/sim_audio_proto.h`); `nbt-sim-gpu` plays it in a window (`--audio on|off`,
  `NBT_SIM_AUDIO`) and counts it (control command `audio`). `audio-smoke [s] [Hz]` plays a
  sine through libasound.
- **Audio connections** (`common/sim_conn_proto.h`): as in a car, an input is heard only while
  its connection is built: `0xb8` for `input_stereo_3`, `0x1d0` for `input_stereo_0`, the
  navigation focus for `input_mono_0`; without it the sound plays in time, into silence.
  `sim-most` is the car's ConnectionMaster (`03.00`): building an entertainment source takes
  the one before it off, one that interrupts silences it, and iDrive and the manager's shim
  read each change in its table (`C03`). Programs build them with the unit's `audioconn`,
  which `sim-most` answers in its place. By hand: `sim-most ctl conn build c7` (Bluetooth
  music, as the driver picks it), `remove <id>`, `list`; `sim-ioamp status` says what each
  input played and whether it was heard. Not as a car: iDrive has no screen of its own for
  the source, so it does not go to it; the driver's sources make no sound here. That `0xb8`
  silences entertainment and is missing from the table is taken from the firmware's names and
  the car logs seen so far, not measured.
- **SSH** starts above the applications (`on -p 30`), iDrive as in the car (priority 10): a busy
  application slows iDrive down here as there, never the checks that watch it.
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
  scroll bars, the chosen tile in the overview of the tiles (MENU in the main menu), and the
  car's shadow, badge and lamps.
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
  - The EntryNav2's `HmiMain3D.service` gets the same setting (`units/HmiMain3D.service.d`): its
    menus move at 60 frames a second (were at 2 or 3).
- **Coding** (`guest/common/sim_coding.c` → `sim-coding`, `guest/evo/coding.conf`): iDrive reads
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
- The kernel of NBT EVO and NBT runs with `-mL` (a program is in memory whole when it starts):
  paged in from the USB disk on first use, a coded iDrive stopped the guest for good in most runs,
  NBT's about once in twenty starts with a manager installed (the pager waiting for the disk
  driver, the disk driver for a page).

## NBT

`HU_NBT`, Intel Atom: `qemu-system-i386 -M pc` under KVM (TCG without `/dev/kvm`), SSH up 3 s after
QEMU starts. No capture from a unit exists, so its display follows what the manager's
developers read in the firmware. More: [guest/nbt/README.md](../guest/nbt/README.md).

- **Firmware** (`host/nbtsim/nbt_firmware.py`): iDrive, its pictures and the unit's libraries come
  out of BMW's flash data, the newest version for the unit. `setup.sh --psdzdata` does it;
  `python3 -m nbtsim.nbt_firmware <swe> <out> [--version V]` (in `host/`) by hand.
- **iDrive** (`HmiMain3D`, unmodified) starts with `sim-hmi`, in its main menu after 6 s. NBT Manager's
  plugin loads in it from the writable plugin folder. `guest/nbt/hmi/` holds what no package has:
  `libwal` (its window at WalServer) and empty NVIDIA libraries it only links to.
- **iDrive's shaders** are binaries for its own GPU, but the unit holds their sources too, as files and
  inside its 3D scenes: `gles_shader_binary.c` finds the source of each binary and compiles that.
- **Coding** (`guest/nbt/coding.conf`): as NBT EVO's, a car by name on `/sysetpage`.
- **Settings service** (`guest/nbt/sim_syset.c` → `sim-syset`): the language, units and display
  settings iDrive asks for. On a unit their master runs on its other processor, which is not here.

- **Boot**: `mkifs` image with a multiboot header in front (`host/nbtsim/multiboot.py`), loaded
  by `-kernel`. No IPL, GRUB or U-Boot.
- **Shared with NBT EVO**: host tools, disk and snapshot handling, `boot.sh`, `sim-screen`,
  `starter-sim`, `OnOffDSICommander`, the compositor. The boot image is a target head and tail
  around `guest/common/image.body.in`.
- **Unit facts the installer probes**: `uname -n` `hu-intel`, `uname -p` `x86`,
  `/opt/hmi/data/ro/Plugins`, `nbt_version.txt` `NBT_…`, plugin folder
  `/var/opt/hmi/data/rw/Plugins` writable without a remount.
- **Display** (`guest/nbt/`): `sim-screen` in WAL mode keeps WalServer's window table (id, z,
  visible; lower z in front), attaches `/dev/WAL`, writes WalServer's notices to the system log
  and shadows `/opt/sys/bin/WalControl` (`info`, `zorder <id> <z>`, `<id> visible 0|1`).
  `/lib/libKD.so`, `libEGL.so` (with `EGL_KHR_lock_surface`) and `libGLESv2_CM.so` give the
  manager its KD window. Details and the test controls: [guest/nbt/README.md](../guest/nbt/README.md).
- **MOST service** (`sim-most`, with the unit's `opt/sys` from `--opt`): the unit's servicebroker
  and `libsys_dsi_base.so.2`, serving `MOSTSubSystemIntel.DSYSMOSTServer` 4.4. The controller is
  the older CentralControlSystem (`E5.01`): turns in `C10` (the knob's position, sent once as
  the base when a client registers the controller), keys in `C20`; iDrive sets the knob up with
  `C30`, and the controller answers and counts from the position given there. Same `sim-most ctl` commands
  as NBT EVO; the window's keys drive it. Without the unit's files no MOST service starts.
- **Sound**: QEMU's AC'97 card with the SDK's `io-audio -d i8x0`, as the unit's `io-audio`
  serves `libasound.so.2` programs (`/dev/snd/pcmPreferredp`). Headless the card writes
  `<run dir>/sound.wav`; in a window it plays on the host (`NBT_SIM_AUDIO=off`: none,
  `NBT_SIM_AUDIODEV`: QEMU's back end). `audio-smoke [s] [Hz]` plays a sine.
- **Phone**: iDrive's Wi-Fi access point `uap0` (172.16.222.1) is a second card, its port
  8080 forwarded to the host (`SimSupervisor.phone_port`: the SSH port + 6000, 8223 by
  default). `host/nbtsim/phone.py` is a phone paired earlier (its trust record written in the
  guest) speaking the manager's signed phone protocol: it uploads packages, reads the apps and
  their logs; Install and Open are pressed with the controller, as in a car. `uaputl` is a
  stand-in that names the access point (`NBT-SIM`), for the manager's pairing code.
- **Applications**: they draw through the same KD/EGL stand-ins as the manager (SDK 0.23.0
  and later: by the CPU, no GL) and play through `io-audio`.
- **Packet filter**: io-pkt's `pf` (`lsm-pf-v6.so`, `pfctl`), an open ruleset, as the unit
  has one: the manager opens its phone and application ports in it (both targets).
- **Without `--psdzdata`** there is no iDrive: the manager shows alone, and what holds iDrive
  itself (Android Auto) is not stopped by the forced escape (BACK held 5 s).
- **No audio connections**: the unit has no `audioconn`; everything `io-audio` plays is heard.

## EntryNav2

`HU_ENTRYNAV2`, ARMv7 with Linux 3.12.25: `qemu-system-arm -M virt`, no QNX and no U-Boot. SSH is up
after 3 s, the main menu after about 20. Everything under `guest/entrynav2/`; the PC's side is
`host/nbtsim/entrynav2.py`.

- **Firmware** (`host/nbtsim/entrynav2_firmware.py`): the unit's whole system comes out of BMW's
  flash data, the newest version, onto `/dev/vda`, read-only as on the unit; `/var/local` is
  `/dev/vdc`. `python3 -m nbtsim.entrynav2_firmware <swe> --list [REGEX]` (in `host/`) shows its files.
- **Kernel** (`kernel/build.sh`): the unit's version from kernel.org with the compiler of its time
  and a patch for QEMU's board. The unit's own kernel is for its own board.
- **`/nbt-sim`** (`/dev/vdb`): what the simulator adds, a disk of its own, rebuilt by each
  `nbt-sim init --target entrynav2 --skip-qcow2`. `init` prepares what the unit's first program
  prepares and starts the unit's systemd; `services.conf` lists the services of BMW's that start.
  Files that differ are mounted over the unit's, which stay as they are. Logs: `/tmp/nbt-sim/`.
- **Built against glibc 2.15**, the unit's, from Ubuntu 12.04's packages (`sysroot.sh`), with any
  armhf compiler.
- **Picture**: the unit's Wayland compositor (`winston`) and LayerManager run unmodified.
  `winston_output.c` is its output, `sim-screen` hands its picture to `nbt-sim-gpu` and shows a
  standby picture before; `libEGL`, `libGLESv2` and `libpvr_wlegl` take the PowerVR driver's
  place, over the same GL stream as NBT EVO's. The shared memory is the last 32 MB of the
  machine's memory (`window.h`). `gl-smoke` draws a test picture.
- **Shaders**: as NBT EVO's, binaries translated by `guest/common/gles_shader_binary.c`. The
  replacements are NBT EVO's too: `shaders.map` names the binaries that are the same shader.
- **Coding** (`coding.conf`, `host/nbtsim/entrynav2_coding.py`): the car by name, a 3 Series with
  the 8.8" display; where each value goes is read from the unit's own files when the disk is made.
  After a change: `init --skip-qcow2`.
- **MOST service**: the unit's `vmostd`, unmodified, with `libsimcar.so` for the ring: the network
  master and the same car as NBT EVO's (`guest/common/car_model.h`).
  `/nbt-sim/bin/sim-most ctl turn|push|tilt|key|set|send|status` as there; log `/tmp/nbt-sim/car.log`.
- **Sound**: the unit's amplifier is ALSA card 0, eight channels (`/etc/asound.conf`: music on two,
  guidance, telephone and others on one each). Here card 0 is the kernel's loopback; `sim-sound`
  records its other end and mixes it to stereo for the PC. `/nbt-sim/bin/audio-smoke [name] [ms]`
  plays a tone through one of the unit's names (`entertainment`, `navi`, `tel_out1`...).
- **iDrive's log**: the unit's own diagnostic log, `dlt-receive -a localhost`.
- **NBT Manager** is being written for this unit; the simulator is ready for it.
  `tests/verify_entrynav2_manager.py` installs a release as the installer does (`/` writable
  meanwhile), and iDrive loads its plugin after a restart: BMW Apps are coded, without which it
  loads none. `tools/manager_gate.py --target entrynav2` builds one from a manager checkout
  (`NBT_TOOLCHAIN`: the toolchain with the Linux target); `nbt-sim app --target entrynav2
  --release <file>`, or a file dropped on the window, shows it. The manager's log is written once
  `/var/opt/nbt-manager/manager/debug.log` exists.
- **The phone's Wi-Fi** is `wlan0`, 172.16.222.49/28 as the unit's Wi-Fi service gives it, behind the unit's own packet filter; the PC
  reaches the manager's port 8080 there on SSH's port + 6000 (`nbtsim.phone.SimPhone`).
- **Not there**: USB, Bluetooth, navigation, and the online and telephone services (iDrive runs
  without them).
