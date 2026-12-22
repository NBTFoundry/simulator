/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's panel mat_fb_mirrored.
 * Its picture packs masks in its channels; the tab column's mirror band: blue channel. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump float opacity;
varying mediump vec2 uv;
uniform mediump vec3 CO;
void main() {
  gl_FragColor = vec4(CO, texture2D(t, uv).b * opacity);
}
