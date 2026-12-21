/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's panel mat_list_edge_l1.
 * Its picture packs masks in its channels; the list's left edge: a one-pixel line in blue, its fade along the edge in green. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump vec3 CO_EDGE;
uniform mediump float intensity;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(CO_EDGE * intensity, texture2D(t, uv).b * texture2D(t, uv).g * opacity);
}
