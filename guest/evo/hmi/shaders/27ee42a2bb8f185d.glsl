/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's panel mat_fb_edge_l.
 * Its picture packs masks in its channels; the tab column's left edge: a one-pixel line in blue. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump float opacity;
varying mediump vec2 uv;
uniform mediump float intensity;
uniform mediump vec3 CO_EDGE;
void main() {
  gl_FragColor = vec4(CO_EDGE * intensity, texture2D(t, uv).b * opacity);
}
