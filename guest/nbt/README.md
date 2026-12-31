<!-- SPDX-License-Identifier: MPL-2.0 -->
# NBT (`HU_NBT`, `qnx6.5-x86`) target

Guest files of `--target nbt`. Everything else is shared: `guest/common/`, `host/nbtsim/`.

| File | Is |
| --- | --- |
| `image.head.in`, `image.tail.in` | The boot image around `guest/common/image.body.in`: `startup-apic`, `devc-ser8250`, `pci-bios`, `pax`, the display stand-ins |
| `sim_wal.c` | `/opt/sys/bin/WalControl` (shadowed by `sim-screen`) and the test controls |
| `libkd.c`, `libegl_kd.c`, `libgles_cm.c` | `/lib/libKD.so`, `/lib/libEGL.so`, `/lib/libGLESv2_CM.so`: what the manager opens for its KD window |
| `sim_kd.h` | Their shared window record and the fault file |
| `scripts/sim-hmi`, `hmi/` | iDrive's start, and the libraries it needs that no package holds |
| `coding.conf`, `sim_syset.c` | The car's coding by name, and the settings iDrive asks for |

## What it reproduces, and from what

No trace of a unit is used. The window server's behaviour is the manager's own reading
of the firmware (`manager/docs/original-nbt.md`, `src/display/wal_*.cpp`, the SDK's
`nbt/app/video_kd.hpp`): a change here that the manager's tests do not ask for is a guess. The
z values of the unit's windows are not known and are chosen to leave room between them.

- Window table in `sim-screen` (`NBT_SIM_COMPOSITOR=wal`): id, z, visible. Lower z in front; at
  the same z the newer window. At boot: iDrive `0x100` z 5 shown, and hidden `0x400` z 1,
  `0x41d` z 2, `0x41c` z 3 (videos).
- A KD window's caption is its WAL id in decimal; it starts hidden at z = the id's low 16 bits.
- `WalControl info` prints the table as libwal does (to the system log too for NBT Manager
  before 0.60.4, which reads it there); every change writes WalServer's notice
  (`visibility changed`, `zorder changed`, `NEW WINDOW DATA`, `destroyed`).
- A client that ends without destroying its window loses it.
- EGL: configs 565 and 8888 with `EGL_KHR_lock_surface`; a locked surface cannot be current or
  swapped; the bitmap is top-down. GLES: `glClear`, and one
  textured rectangle through the unit's own ContentShader binaries, no shader compiler.

## Test controls

```sh
sim-wal sim list                      # WAL 0x<id> z=<z> visible=<0|1> bound=<0|1>
sim-wal sim window 0x41c 3 1          # a unit window made or changed: the camera shown
sim-wal sim destroy 0x41c
sim-wal sim wake                      # WalServer's "wake up" notice
```

`/dev/shmem/sim-kd.conf`, one `key=value` per line, read at each call:

| Key | Effect |
| --- | --- |
| `configs=565lg,8888l` | The EGL configs offered: `565`, `8888` or `8880`, then `l` (lockable), `g` (GLES 2). `565l,8880g`: a unit whose GLES window cannot be locked (L15184A) |
| `fail=<step>` | That step refuses: `kdinit`, `eglinit`, `window`, `surface`, `lock`, `swap`, `shader`, `link`, `draw` |
| `hang=<step>` | That step never returns |
| `swap_needs_context=1` | `eglSwapBuffers` refuses without a current context |

## Differences from NBT EVO

- `qemu-system-i386 -M pc -cpu n270,-ss -smp 2`, KVM; multiboot `-kernel`, no U-Boot.
- Stock `pci-bios` (two attachers of the shared-memory device: `PCI_SHARE`), `io-usb -dehci`.
- No `tar` in the x86 toolchain: `/opt` is unpacked with `pax`.
- `/opt` is what `nbt_firmware.py` takes out of BMW's flash data; without it a skeleton (folders and
  `nbt_version.txt`).
- No capture shim, no `starter.cfg` edit, no remount for the plugin folder.
- Panel 1280×480; the host compositor's size reaches the guest through the shared header.
