/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's scrollbar mat_bg.
 * Its picture packs masks in its channels; the track: a thin line where the green one has a gap. */
precision mediump float;
uniform lowp sampler2D tex0;
uniform mediump vec3 CO_BG;
uniform mediump float opacity;
varying mediump vec2 varCoord;
void main() {
  gl_FragColor = vec4(CO_BG, texture2D(tex0, varCoord).b * 0.3 * opacity);
}
