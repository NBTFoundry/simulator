/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_flare1 (added light).
 * Its picture packs masks in its channels; a flare: blue channel. */
precision mediump float;
uniform lowp sampler2D t0;
uniform mediump vec3 CO;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(CO, texture2D(t0, uv).b * opacity);
}
