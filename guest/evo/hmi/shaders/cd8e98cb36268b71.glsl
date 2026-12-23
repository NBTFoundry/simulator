/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_edge2.
 * Its picture packs masks in its channels; the cursor's edge: blue channel. */
precision mediump float;
uniform lowp sampler2D t0;
uniform mediump vec3 CO_YELLOW;
uniform mediump float intensity;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(CO_YELLOW * intensity, texture2D(t0, uv).b * 0.6 * opacity);
}
