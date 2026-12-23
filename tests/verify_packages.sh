#!/bin/sh
# SPDX-License-Identifier: MPL-2.0
# The packages ./setup.sh asks for, in clean systems: its own line installs them, nothing is missing
# then, the window builds and works, and the host tests pass. Needs podman or docker; 2 minutes each,
# side by side.
#
#   tests/verify_packages.sh [image...]
set -eu
cd "$(dirname "$0")/.."
[ $# -gt 0 ] || set -- debian:13 ubuntu:25.10 fedora:43 archlinux:latest
engine=$(command -v podman || command -v docker) || { echo "verify_packages: podman or docker is needed" >&2; exit 1; }
out=$(mktemp -d "${TMPDIR:-/tmp}/nbt-sim-packages-XXXXXX")

# In the container: README's Python first, then what setup prints.
cat > "$out/inside.sh" <<'INSIDE'
set -eu
. /etc/os-release
case $ID in
debian|ubuntu) apt-get update -qq; yes="apt-get install -y -qq --no-install-recommends"; $yes python3 ca-certificates; more="xvfb libxtst6 libgl1-mesa-dri" ;;
fedora) yes="dnf install -y -q"; $yes python3; more="xorg-x11-server-Xvfb libXtst mesa-dri-drivers which" ;;
arch) printf '[multilib]\nInclude = /etc/pacman.d/mirrorlist\n' >> /etc/pacman.conf
	yes="pacman -S --needed --noconfirm --quiet"; pacman -Syu --noconfirm --quiet python; more="xorg-server-xvfb libxtst mesa which" ;;
esac
cp -r /simulator /work && cd /work && rm -rf build/host
missing() {
	PYTHONPATH=host python3 -c 'from nbtsim import setup_cmd as s
rows = [r for r in s.missing_packages(list(s.UNITS)) if not r[3].startswith("aur:") or not s.shutil.which("pacman")]
print(s.install_line(rows).splitlines()[0] if rows else "")'
}
line=$(missing)
echo "setup asks: $line"
$yes $(echo "$line" | sed 's/^sudo [a-z-]* \(install\|-S --needed\) //')
[ -z "$(missing)" ] || { echo "still missing: $(missing)"; exit 1; }
$yes $more
make host test
python3 tests/verify_window.py
INSIDE

for image; do
	log="$out/$(echo "$image" | tr '/:' '--').log"
	(
		if "$engine" run --rm -v "$PWD:/simulator:ro" -v "$out/inside.sh:/inside.sh:ro" "$image" sh /inside.sh > "$log" 2>&1
		then echo "passed  $image"
		else echo "FAILED  $image  $log"; tail -n 15 "$log"; touch "$out/failed"
		fi
	) &
done
wait
[ ! -e "$out/failed" ]
