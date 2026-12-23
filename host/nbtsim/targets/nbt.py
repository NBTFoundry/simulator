# SPDX-License-Identifier: MPL-2.0
"""Original BMW NBT (HU_NBT, qnx6.5-x86) target specification."""
from __future__ import annotations

from .base import TargetSpec

NBT_TARGET = TargetSpec(
    id="nbt",
    display_name="BMW NBT (HU_NBT)",
    platform="qnx6.5-x86",
    qnx_cpu="x86",
    qnx_variant="gcc_ntox86",
    cross_prefix="i486-pc-nto-qnx6.5.0-",
    hostname="hu-intel",
    qemu_bin="qemu-system-i386",
    qemu_machine="pc",
    # An Atom of the head unit's core (32-bit, SSSE3); ss hidden, which KVM
    # hosts may lack. Two logical CPUs, as its Hyper-Threading.
    qemu_cpu="n270,-ss",
    ram_mb=1024,
    smp=2,
    uses_uboot=False,
    use_kvm=True,
    hmi_root="/var/opt/hmi/data/rw",
    hmi_ro="/opt/hmi/data/ro",
    hmi_partition=None,
    ro_opt_partition=False,
    capture_shim=False,
    panel=(1280, 480),
    default_ssh_host="127.0.0.1",
    default_ssh_port=2223,
    default_ssh_user="root",
    default_ssh_password="ts&SK412",
    car_ip="169.254.199.99",
    internal_ip="160.48.199.99",
    sda0_mbr_type=179,
    sda1_mbr_type=178,
    sda1_size_mb=1024,  # room for applications and their files (the manager keeps 256 MiB free)
    ivshmem_size_mb=32,
    pci_addrs={
        # Slots 0x1 (PIIX3) and 0x2 (VGA) are the PC's own.
        "e1000": "0x3",
        "ivshmem": "0x4",
        "usb_ehci": "0x5",
        "sound": "0x6",
        "wifi": "0x7",
    },
    # The unit's x86 node plays through io-audio (USB to the amplifier); here the SDK's
    # io-audio drives an AC97 card, so libasound programs work as on the unit.
    qemu_sound="AC97,addr=0x6",
    # iDrive's access point uap0, where the manager serves the phone (boot.sh names the card).
    phone_ip="172.16.222.1",
    target_bins=("sim-wal", "kd/libKD.so", "kd/libEGL.so", "kd/libGLESv2_CM.so", "sim-most", "sim-coding", "sim-syset", "audio-smoke",
                 *(f"hmi/{name}" for name in ("libKD.so", "libEGL.so", "libGLESv2_CM.so", "libwal_nvidia.so", "libheartbeat.so.3", "libhmitrace.so",
                                              "libnvgpu.so", "libnvrmsys.so", "libnvsys.so", "libnvblt.so"))),
    opt_layout_dirs=("hmi/data/ro/Plugins", "sys/etc", "sys/bin"),
    opt_layout_links=(),
    opt_minimal_prefixes=("sys/", "hmi/lib/", "hmi/data/ro/Plugins/", "conn/bin/"),
    opt_required=False,
    firmware_version="NBT_M15392A",
    default_skip_opt_prefixes=(
        "nav/",
        "speech/",
    ),
)
