/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's background mat_sky.
 * Its picture packs masks in its channels; a horizon glow: the picture's green channel is its shape. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump vec3 CO;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(CO, texture2D(t, uv).g * 0.4 * opacity);
}
