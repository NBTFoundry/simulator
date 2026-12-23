#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Empty libraries under the names of the unit's own, to link gl-smoke and audio-smoke with.
#   unit-libs.sh <compiler prefix> <folder>
set -euo pipefail
cc=$1gcc out=$2
mkdir -p "$out"
while read -r file soname names; do
    for n in $names; do
        case $n in *_interface) echo "const int $n[5] = {0};" ;; *) echo "void $n(void) {}" ;; esac
    done | "$cc" -shared -fPIC -nostdlib -w -Wl,-soname,"$soname" -o "$out/$file" -xc -
done <<'LIST'
libwayland-client.so libwayland-client.so.0 wl_registry_interface wl_compositor_interface wl_surface_interface wl_proxy_marshal_constructor wl_proxy_add_listener wl_display_connect wl_display_roundtrip wl_display_dispatch_pending
libilmCommon.so libilmCommon.so.1.2.0 ilm_initWithNativedisplay
libilmClient.so libilmClient.so.1.2.0 ilm_surfaceCreate
libilmControl.so libilmControl.so.1.2.0 ilm_layerCreateWithDimension ilm_layerRemove ilm_layerAddSurface ilm_layerSetVisibility ilm_surfaceSetVisibility ilm_surfaceSetSourceRectangle ilm_surfaceSetDestinationRectangle ilm_displaySetRenderOrder ilm_getScreenIDs ilm_commitChanges
libasound.so libasound.so.2 snd_pcm_open snd_pcm_set_params snd_pcm_writei snd_pcm_recover snd_pcm_drain snd_pcm_close snd_strerror
LIST
