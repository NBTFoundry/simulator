#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# What the EntryNav2's programs are compiled against: the headers and libraries of glibc
# 2.15, the unit's C library, as Ubuntu 12.04 built them for the same processors.
#   sysroot.sh <download-dir> <sysroot>
set -euo pipefail
dl=$1 out=$2
mkdir -p "$dl"
rm -rf "$out.new"
mkdir -p "$out.new"
while read -r sum deb; do
    if [ ! -f "$dl/$deb" ]; then
        curl -fsSL -o "$dl/$deb.new" "https://launchpad.net/ubuntu/+archive/primary/+files/$deb"
        mv "$dl/$deb.new" "$dl/$deb"
    fi
    echo "$sum  $dl/$deb" | sha256sum -c --quiet -
    ar p "$dl/$deb" data.tar.gz | tar -C "$out.new" -xz
done <<'LIST'
dce3e082915c7757379e44435ad71fdbb834ff0cbff67749a5d01420a236dd6c libc6_2.15-0ubuntu20.2_armhf.deb
6330e4cc60d0a2334a7cb1f3a60810d6e5d5e03e6ad8014034aa21a91f06ff74 libc6-dev_2.15-0ubuntu20.2_armhf.deb
d760344c40dfbef68e0c7d2dcf5904d9cc3b44548b6db962c33c62d3ed9a0e2f linux-libc-dev_3.8.0-35.50_armhf.deb
LIST
# The -dev package's links are absolute: the machine's own libraries, not these.
find "$out.new" -type l -lname '/*' | while read -r link; do
    ln -sfn "$(realpath -m --relative-to="$(dirname "$link")" "$out.new$(readlink "$link")")" "$link"
done
# GCC 16 links this by itself, with nothing in it these programs use.
printf '!<arch>\n' > "$out.new/usr/lib/arm-linux-gnueabihf/libatomic_asneeded.a"
rm -rf "$out"
mv "$out.new" "$out"
