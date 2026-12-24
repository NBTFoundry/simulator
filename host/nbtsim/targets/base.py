# SPDX-License-Identifier: MPL-2.0
"""Target specification shared across NBT EVO and NBT simulators."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class TargetSpec:
    """Describes one head-unit simulator target."""

    id: str                          # "evo" or "nbt"
    display_name: str                # "BMW NBT EVO (HU_NBT2)"
    platform: str                    # "qnx6.5-armv7le" or "qnx6.5-x86"
    qnx_cpu: str                     # "armle-v7" or "x86"
    qnx_variant: str                 # "gcc_ntoarmv7le" or "gcc_ntox86"
    cross_prefix: str                # "arm-unknown-nto-qnx6.5.0eabi-"
    hostname: str                    # "hu-omap"
    qemu_bin: str                    # "qemu-system-arm" or "qemu-system-i386"
    qemu_machine: str                # "virt,highmem=off" or "pc"
    qemu_cpu: str                    # "cortex-a15" or "n270,-ss"
    ram_mb: int                      # 1536 (evo) or 1024 (nbt)
    smp: int                         # 1 (evo initial) or 2 (nbt)
    uses_uboot: bool                 # True for ARMv7 virt, False for x86 multiboot
    hmi_root: str                    # "/opt/hmi/ID5/data/ro" or "/var/opt/hmi/data/rw"
    hmi_partition: Optional[str]     # "/net/hu-omap/fs/sda0" or None
    ro_opt_partition: bool           # True for EVO (/fs/sda0 RO at boot)
    capture_shim: bool               # True for EVO
    default_ssh_host: str            # "127.0.0.1"
    default_ssh_port: int            # 2222
    default_ssh_user: str            # "root"
    default_ssh_password: str        # published head-unit default
    car_ip: str                      # "169.254.199.119"
    internal_ip: str                 # "160.48.199.119"
    sda0_mbr_type: int               # 179 (0xb3)
    sda1_mbr_type: int               # 178 (0xb2)
    sda1_size_mb: int                # 1024
    ivshmem_size_mb: int             # 32
    pci_addrs: Dict[str, str] = field(default_factory=dict)
    use_kvm: bool = False            # x86 guests: KVM when /dev/kvm is usable, else TCG
    icount_shift: Optional[str] = None  # TCG: "0" = the guest's clock counts 1 ns an instruction while busy
    hmi_ro: str = "/opt/hmi/ID5/data/ro"   # iDrive's read-only folder (its Plugins: the installer's probe)
    panel: Tuple[int, int] = (1440, 540)   # the car screen, pixels
    # /opt on the disk: folders and links that must exist, what --minimal-opt keeps,
    # and the build written to opt/sys/etc/nbt_version.txt when the dump has none.
    opt_layout_dirs: Tuple[str, ...] = ("hmi/ID5/data/ro/Plugins", "sys/etc")
    opt_layout_links: Tuple[Tuple[str, str], ...] = (
        ("hmi/bin", "ID5/bin"),
        ("hmi/data", "ID5/data"),
        ("hmi/lib", "ID5/lib"),
    )
    opt_minimal_prefixes: Tuple[str, ...] = (
        "sys/",
        "hmi/otf/",
        "hmi/ID5/lib/",
        "hmi/ID5/data/ro/Plugins/",
        "hmi/ID5/data/ro/PluginsCoded/",
        "conn/bin/",
    )
    opt_required: bool = True        # False: without --opt, a skeleton /opt is made
    firmware_version: str = ""       # e.g. "NBT_M15392A"
    # Staged into the image besides the shared guest programs, built by the
    # Makefile (build/<target>/).
    target_bins: Tuple[str, ...] = ()
    default_skip_opt_prefixes: Tuple[str, ...] = ()
    extra_qemu_args: List[str] = field(default_factory=list)
    # A sound card QEMU plays through its own audio back end (qemu_audiodev), e.g.
    # "AC97,addr=0x6"; empty: the guest plays into the shared-memory ring instead.
    qemu_sound: str = ""
    # The address on which the phone reaches the manager (the unit's Wi-Fi, a second
    # card in pci_addrs["wifi"]); its port 8080 is forwarded to SimSupervisor.phone_port, 8081 to that + 1000.
    phone_ip: str = ""
    phone_prefix: int = 24

    # "qnx", or "linux": the EntryNav2 (entrynav2.py makes its disks and QEMU's command).
    os: str = "qnx"
    # The simulated car's controller on the unit; `<controller> ctl key menu` presses MENU.
    controller: str = "/proc/boot/sim-most"

    @property
    def plugins_dir(self) -> str:
        return f"{self.hmi_root}/Plugins"

    def phone_forwards(self, port: int) -> str:
        """QEMU's words for the manager's two ports on the unit's Wi-Fi: 8080 while it is open, and
        8081, from which a phone opens it, 1000 above the first."""
        host = self.default_ssh_host
        return f"hostfwd=tcp:{host}:{port}-{self.phone_ip}:8080,hostfwd=tcp:{host}:{port + 1000}-{self.phone_ip}:8081"
