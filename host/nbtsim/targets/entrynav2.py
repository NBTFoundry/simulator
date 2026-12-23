# SPDX-License-Identifier: MPL-2.0
"""BMW EntryNav2 (HU_ENTRYNAV2, linux-armv7hf) target specification."""
from __future__ import annotations

from .base import TargetSpec

ENTRYNAV2_TARGET = TargetSpec(
    id="entrynav2",
    display_name="BMW EntryNav2 (HU_ENTRYNAV2)",
    platform="linux-armv7hf",
    os="linux",
    qnx_cpu="",
    qnx_variant="",
    cross_prefix="arm-linux-gnueabihf-",
    hostname="entrynav2",
    qemu_bin="qemu-system-arm",
    qemu_machine="virt,highmem=off,gic-version=2",
    qemu_cpu="cortex-a15",  # the unit's own core
    ram_mb=1536,
    smp=2,
    uses_uboot=False,
    hmi_root="/opt/hmi/data/ro",
    hmi_ro="/opt/hmi/data/ro",
    hmi_partition=None,
    ro_opt_partition=True,
    capture_shim=False,
    panel=(1280, 480),
    default_ssh_host="127.0.0.1",
    default_ssh_port=2227,
    default_ssh_user="root",
    default_ssh_password="ts&SK412",
    car_ip="169.254.199.119",
    internal_ip="160.48.199.119",
    sda0_mbr_type=0,
    sda1_mbr_type=0,
    sda1_size_mb=1024,  # /var/local
    ivshmem_size_mb=32,
    opt_layout_dirs=(),
    opt_layout_links=(),
    opt_minimal_prefixes=(),
    controller="/nbt-sim/bin/sim-most",
    # iDrive's access point wlan0, where the manager serves the phone (guest/entrynav2/init).
    phone_ip="172.16.222.49",
    phone_prefix=28,
)
