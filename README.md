<!-- SPDX-License-Identifier: MPL-2.0 -->
# NBTFoundry Simulator

Clean-room multi-target BMW **NBT EVO (`qnx6.5-armv7le`)** and future **Original NBT (`qnx6.5-x86`)** QNX 6.5 simulator for pre-release testing of NBT Manager, plugins, iDrive modifications, and the Installer.

Licensed under **MPL-2.0**. This repository contains **zero** BMW binaries, PSdZData, QNX SDP binaries, or generated disk images/keys. `nbt-sim init` ingests your local firmware dump and QNX 6.5 SP1 toolchain into `~/.cache/nbt-sim/<target>/` outside this repository.

## Multi-Target Architecture

All host orchestration, QCOW2/CoW image generation, QMP snapshot management, SSH utilities, and shared QNX 6.5 guest tools (`guest/common/`) are parameterized by `--target evo | nbt` (default: `evo`):

- `host/nbtsim/targets/evo.py` — BMW NBT EVO (`HU_NBT2`, ARMv7 Cortex-A15, stock `qemu-system-arm -M virt,highmem=off`, `CACHE_NOP=1`, `pci-virt` + stock `devnp-e1000.so`, stock USB EHCI + `devb-umass` over real MBR-partitioned `qnx6` QCOW2, `ivshmem-plain,master=on`).
- `host/nbtsim/targets/nbt.py` — Placeholder spec for future Original NBT (`HU_NBT`, Intel Atom x86, `startup-apic` multiboot, writable `/var/opt/hmi/data/rw/Plugins`).

## Quick Start

```sh
# 1. Build guest binaries, IFS, uboot-env.bin, host keys, and golden base.qcow2
./bin/nbt-sim init --target evo \
  --opt ~/src/reverse/opt \
  --qnx-env ~/src/tools/qnx-6.5sp1-tools

# 2. Boot an ephemeral CoW overlay (base.qcow2 stays untouched)
./bin/nbt-sim up --target evo

# 3. Inspect or connect over SSH
./bin/nbt-sim status
./bin/nbt-sim ssh "uname -s -n -p"

# 4. Instant QMP snapshots & clean reset
./bin/nbt-sim snapshot save clean-boot
./bin/nbt-sim snapshot load clean-boot
./bin/nbt-sim reset
./bin/nbt-sim down
```

## Phase 1 Implementation & Verified Behavior

- **0-second automatic U-Boot boot (`uboot-env.bin`)**: sparse 64 MiB `pflash` unit 1 carrying a 256 KiB CRC32-protected U-Boot environment (`bootdelay=0`, direct `fatload virtio 0:1 0x40200000 ifs.bin; go 0x40200000`) — avoids `vvfat` `boot.scr.uimg` zero-size buffer errors and survives `appreset` reboots automatically.
- **`startup-virt` RAM patch (`256 MB` → `1536 MB`) & `uname`**: `guest/evo/patch_startup_ram.py` patches `init_raminfo` (`FreeMem:1504Mb/1536Mb` verified). Stock `setconf MACHINE armle` populates `_CS_MACHINE` (omitted by `startup-virt`) so stock `uname -s/-n/-p/-a` works cleanly.
- **Clean-room `/dev/pci` (`pci-virt`) & stock QNX networking**: exposes QEMU `virt,highmem=off` ECAM (`0x3f000000`) and GIC INTx routing, unlocking unmodified `devnp-e1000.so` (`wm0`/`en0`), `lsm-qnet.so` (`/net/hu-omap` with built-in `ndp` resolver), `random -t -p` (`/dev/urandom`), `/etc/protocols`, and `inetd`/`sshd`.
- **Real `qnx6` QCOW2 provisioning & RO/RW remount**: QNX 6.5 SP1 Linux host `mkxfs` omits `qnx6`, so `nbt-sim init` runs a one-shot native QNX provisioning boot using stock `mkqnx6fs` and `/usr/bin/tar` over a staging USB drive (`snapshot=on`). Runtime `devb-umass ... qnx6 sync=optional` prevents `fs-qnx6.so` `EROFS` (`hardware lack of SYNC`), enabling authentic RO `/fs/sda0` at boot plus `mount -uw /net/hu-omap/fs/sda0` and `mount -ur`.
- **Real `servicebroker` + `starter-sim`**: unmodified `/opt/sys/bin/servicebroker -i1000 -t -f/etc/servicebroker.cfg` runs cleanly. Unmodified BMW `/opt/sys/bin/starter -c /opt/sys/etc/starter.cfg` boots and populates `/dev/starter/*`, but blocks `OPT_DEBUG`'s `inetd`/`qconn` on Interface 36 (`Pkg 51 NET` / `WAIT_VARIANT` waiting on missing OMAP5 hardware binaries such as `pci-omap543x`, `dev-i2c`, `devb-ahci-hbomap5`, `tiler`). Therefore clean-room `starter-sim` serves `/dev/starter/start` (`devctl 0x800c050f` / `0xc0080508`) and `OPT_DEBUG` activation by default until later phases add variant stubs.
- **`OnOffDSICommander appreset`**: clean-room binary syncs, remounts `/fs/sda0` RO, and emits a serial sentinel triggering QMP `system_reset` with automatic U-Boot re-entry.
- **Fast QMP snapshots & `ivshmem-plain`**: read-only `vvfat` (`fat:<dir>,format=raw,media=disk,readonly=on`) and `ivshmem-plain,master=on` enable sub-100 ms snapshots — measured in `tests/verify_phase1.py`: `savevm clean-boot` in **77.9 ms**, `loadvm clean-boot` in **38.9–42.0 ms**.

## Tests

```sh
# Pure host unit tests
python3 -m unittest discover -s tests -p 'test_*.py'

# Live QEMU Phase 1 verification gate
python3 tests/verify_phase1.py
```
