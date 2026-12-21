#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Build the QEMU virt board's startup-virt, libstartup.a and devc-serdebug from the
# QNX 6.5 BSP (third_party/bsp-qnx65-qemu-virt-a15, Apache-2.0), with the QNX 6.5 SP1
# toolchain. The BSP is copied first: its make writes next to the sources.
#   build.sh <qnx65-tools> <bsp-src> <work-dir> <out-dir> <ram-bytes>
set -euo pipefail
tools=$1 src=$2 work=$3 out=$4 ram=$5
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

. "$tools/env.sh"
rm -rf "$work"
mkdir -p "$(dirname "$work")" "$out"
cp -r "$src" "$work"
rm -rf "$work/.git"
patch -s -d "$work" -p1 < "$here/virt.patch"
# RAM at 0x40000000: the size QEMU is given (-m), a multiple of 1 MiB.
ram_mb=$(( ram / 1048576 ))
sed -i "s/MEG(256)/MEG($ram_mb)/" "$work/src/hardware/startup/boards/virt/init_raminfo.c"
grep -q "MEG($ram_mb)" "$work/src/hardware/startup/boards/virt/init_raminfo.c"

# qcc -a runs an archiver this toolchain does not have, with an -EL it refuses.
ar="AR_nto_arm_gcc_qcc=$here/qnx-ar"
export MAKEFLAGS="-I$QNX_TARGET/usr/include"
# The library first: the board links the BSP's, never the SDK's.
make -C "$work/src/hardware/startup/lib" "$ar"
make -C "$work/src/hardware/startup/boards/virt" "$ar"
make -C "$work/src/hardware/devc/serdebug" "$ar"

cp "$work/src/hardware/startup/lib/arm/a.le.v7/libstartup.a" "$out/libstartup.a"
cp "$work/src/hardware/startup/boards/virt/arm/le.v7/startup-virt" "$out/startup-virt"
cp "$work/src/hardware/devc/serdebug/arm/le.v7/devc-serdebug" "$out/devc-serdebug"
