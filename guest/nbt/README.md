<!-- SPDX-License-Identifier: MPL-2.0 -->
# Original NBT (`HU_NBT`, `qnx6.5-x86`) Target Notes

Placeholder for the future Original NBT simulator target sharing `host/nbtsim/` and `guest/common/`.

Planned differences from `evo`:
- CPU / QEMU: `qemu-system-i386 -M pc -cpu n270,-ss -smp 2` with KVM when available (fallback TCG), mirroring `sdk/tools/qnx65-vm/run.sh`.
- Boot: QNX 6.5 `startup-apic` multiboot kernel (no U-Boot / `boot.scr.uimg`).
- Storage: `devb-eide` or `devb-umass` over the shared `host/nbtsim/qcow2.py` MBR `qnx6` pipeline; plugin partition `/var/opt/hmi/data/rw/Plugins` is always writable (no `mount -uw` remount).
- No capture shim (`starter.cfg` edit not applicable).
- Reuses `guest/common/{onoff_commander.c,starter_ctl.c,ivshmem_probe.c,starter_sim.c}` built with `make TARGET=nbt`.
