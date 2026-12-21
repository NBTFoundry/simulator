/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_main_edge_glow2.
 * Its picture packs masks in its channels; an edge glow: blue channel. */
precision mediump float;
uniform lowp sampler2D t0;
uniform mediump vec3 CO_ORANGE;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(CO_ORANGE, texture2D(t0, uv).b * opacity);
}
