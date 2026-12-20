# SPDX-License-Identifier: MPL-2.0
"""Original BMW NBT (HU_NBT, qnx6.5-x86) target specification placeholder."""
from __future__ import annotations

from .base import TargetSpec

NBT_TARGET = TargetSpec(
    id="nbt",
    display_name="BMW Original NBT (HU_NBT / x86 — planned)",
    platform="qnx6.5-x86",
    qnx_cpu="x86",
    qnx_variant="gcc_ntox86",
    cross_prefix="i486-pc-nto-qnx6.5.0-",
    hostname="hu-intel",
    qemu_bin="qemu-system-i386",
    qemu_machine="pc",
    qemu_cpu="n270,-ss",
    ram_mb=1024,
    smp=2,
    uses_uboot=False,
    hmi_root="/var/opt/hmi/data/rw",
    hmi_partition=None,
    ro_opt_partition=False,
    capture_shim=False,
    default_ssh_host="127.0.0.1",
    default_ssh_port=2223,
    default_ssh_user="root",
    default_ssh_password="ts&SK412",
    car_ip="169.254.199.119",
    internal_ip="160.48.199.119",
    sda0_mbr_type=179,
    sda1_mbr_type=178,
    sda1_size_mb=256,
    ivshmem_size_mb=32,
    pci_addrs={
        "e1000": "0x3",
        "ivshmem": "0x4",
    },
    default_skip_opt_prefixes=(
        "nav/",
        "speech/",
    ),
)
