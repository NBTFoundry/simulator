/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's background mat_glow.
 * Its picture packs masks in its channels; a wide glow band: blue channel. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump vec3 CO;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(CO, texture2D(t, uv).b * 0.2 * opacity);
}
