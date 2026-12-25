# SPDX-License-Identifier: MPL-2.0
"""BMW NBT EVO (HU_NBT2, qnx6.5-armv7le) target specification."""
from __future__ import annotations

from .base import TargetSpec

EVO_TARGET = TargetSpec(
    id="evo",
    display_name="BMW NBT EVO (HU_NBT2 / ID6)",
    platform="qnx6.5-armv7le",
    qnx_cpu="armle-v7",
    qnx_variant="gcc_ntoarmv7le",
    cross_prefix="arm-unknown-nto-qnx6.5.0eabi-",
    hostname="hu-omap",
    qemu_bin="qemu-system-arm",
    qemu_machine="virt,highmem=off",
    # cntfrq: the QNX startup counts a 12 MHz timer; QEMU's default 62.5 MHz made
    # the guest's clock run 5.2 times too fast (a `sleep 10` took 1.9 s).
    qemu_cpu="cortex-a15,cntfrq=12000000",
    ram_mb=1536,
    smp=1,
    icount_shift="0",
    uses_uboot=True,
    hmi_root="/opt/hmi/ID5/data/ro",
    hmi_partition="/net/hu-omap/fs/sda0",
    ro_opt_partition=True,
    capture_shim=True,
    default_ssh_host="127.0.0.1",
    default_ssh_port=2222,
    default_ssh_user="root",
    default_ssh_password="ts&SK412",
    car_ip="169.254.199.119",
    internal_ip="160.48.199.119",
    sda0_mbr_type=179,  # 0xb3
    sda1_mbr_type=178,  # 0xb2
    sda1_size_mb=1024,  # room for applications and their files (the manager keeps 256 MiB free)
    ivshmem_size_mb=32,
    pci_addrs={
        "usb_ehci": "0x4",   # INTD -> GIC INTID 38 (slots 0x1-0x2 reserved for virtio defaults)
        "e1000": "0x5",      # INTA -> GIC INTID 36
        "ivshmem": "0x6",    # no INTx used
        "wifi": "0x8",       # INTA -> GIC INTID 35 (the phone's Wi-Fi Direct group, wfd0)
    },
    # The Wi-Fi Direct group wfd0, where the manager serves the phone (boot.sh names the card).
    phone_ip="172.16.222.1",
    target_bins=(
        "startup-virt", "libstartup.a", "devc-serdebug", "pci-virt", "sim-lmc", "gl-smoke", "ilm-smoke", "sim-most", "sim-kombi", "sim-coding", "sim-rtc",
        "sim-ioamp", "audio-smoke",
        "hmi/libKD.so.1", "hmi/libheartbeat.so.3", "hmi/libdce.so.1", "hmi/libtilerusr.so.1", "hmi/libmemmgr.so.1",
        "hmi/libilmClient.gpp.so.1", "hmi/libhmitrace.so",
    ),
    default_skip_opt_prefixes=(
        "nav/",
        "speech/",
        "iba/",
        "hmi/ID5/data/ro/rr/",
        "hmi/ID5/data/ro/bmwm/",
        "hmi/ID5/speech/",
    ),
)
