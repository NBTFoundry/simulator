/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's panel mat_popup_bg.vert: the popup's mesh is one 108 x 160 cell
 * (x 0..108, z -80..80, measured in the draw log); scale_right, scale_top and scale_bottom
 * stretch it over the popup, so the vertices right of, above and below its middle move by them. */
attribute highp vec3 a_Position;
attribute highp vec2 a_TextureCoordinate;
uniform highp mat4 u_MVPMatrix;
uniform highp float scale_right;
uniform highp float scale_top;
uniform highp float scale_bottom;
uniform mediump vec3 CO;
varying mediump vec2 uv;
varying mediump vec3 shd;
void main() {
  vec3 p = a_Position;
  p.x += step(54.0, p.x) * scale_right;
  p.z += step(0.0, a_Position.z) * scale_top - step(0.0, -a_Position.z) * scale_bottom;
  gl_Position = u_MVPMatrix * vec4(p, 1.0);
  uv = a_TextureCoordinate;
  shd = CO;
}
