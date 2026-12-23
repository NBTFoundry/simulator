#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# The EntryNav2 simulator's kernel: Linux 3.12.25, the unit's version, for QEMU's "virt"
# board, with kernel.org's GCC 4.9 (newer compilers do not build it).
#   build.sh <download-dir> <work-dir> <out-zImage>
set -euo pipefail
dl=$1 work=$2 out=$3
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
kernel=linux-3.12.25
gcc=x86_64-gcc-4.9.4-nolibc-arm-linux-gnueabi
mkdir -p "$dl" "$work/lib" "$(dirname "$out")"

fetch() { # url sha256
    local file=$dl/${1##*/}
    if [ ! -f "$file" ]; then
        curl -fsSL -o "$file.new" "$1"
        mv "$file.new" "$file"
    fi
    echo "$2  $file" | sha256sum -c --quiet -
}
fetch "https://cdn.kernel.org/pub/linux/kernel/v3.x/$kernel.tar.xz" \
    57d8c36c01177bd6c5f543269b29d63f1dd218228b81f4f39dd2fc1321c44d9a
fetch "https://cdn.kernel.org/pub/tools/crosstool/files/bin/x86_64/4.9.4/$gcc.tar.xz" \
    df4bbafb808f6d55dbcb983904193a54a90825153a355e74717fff9a30161630

[ -d "$work/gcc-4.9.4-nolibc" ] || tar -C "$work" -xJf "$dl/$gcc.tar.xz"
# The patch's sum names the tree: another patch, a fresh one.
stamp=$(sha256sum "$here/virt.patch" | cut -c1-12)
src=$work/src-$stamp
if [ ! -d "$src" ]; then
    rm -rf "$src.new"
    mkdir "$src.new"
    tar -C "$src.new" --strip-components=1 -xJf "$dl/$kernel.tar.xz"
    patch -s -d "$src.new" -p1 < "$here/virt.patch"
    mv "$src.new" "$src"
fi
# This compiler wants MPFR 4's older name; the newer library serves it.
if [ ! -e "$work/lib/libmpfr.so.4" ] && ! ldconfig -p | grep -q 'libmpfr\.so\.4 '; then
    ln -s "$(ldconfig -p | sed -n 's/.*libmpfr\.so\.6 .*=> //p' | head -1)" "$work/lib/libmpfr.so.4"
fi
make_kernel() {
    LD_LIBRARY_PATH="$work/lib" make -s -C "$src" O="$work/build-$stamp" ARCH=arm \
        CROSS_COMPILE="$work/gcc-4.9.4-nolibc/arm-linux-gnueabi/bin/arm-linux-gnueabi-" \
        HOSTCFLAGS="-O2 -fcommon -fomit-frame-pointer" "$@"
}
mkdir -p "$work/build-$stamp"
make_kernel KCONFIG_ALLCONFIG="$here/config" allnoconfig
# An option this kernel dropped (renamed, or a dependency missing) is an error, not a surprise.
missing=$(grep -E '^CONFIG_[A-Z0-9_]+=y' "$here/config" | grep -vxFf "$work/build-$stamp/.config" || true)
[ -z "$missing" ] || { echo "not in the kernel's configuration:" $missing >&2; exit 1; }
make_kernel -j"$(nproc)" zImage
cp "$work/build-$stamp/arch/arm/boot/zImage" "$out"
