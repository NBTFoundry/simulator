/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's pad mat_edge.
 * Its picture is one mask: the tile's edge. */
precision mediump float;
uniform lowp sampler2D t0;
uniform mediump vec3 CO_YELLOW;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(CO_YELLOW, texture2D(t0, uv).r * 0.6 * opacity);
}
