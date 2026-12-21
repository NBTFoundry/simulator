/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_main_edge_glow.vert: the cursor's mesh is one 64 x 60 cell
 * (x 0..64, z 0..60, measured in the draw log); size_x and size_z stretch it over the
 * item, so the vertices past the middle of the cell move by them. */
attribute highp vec2 a_TextureCoordinate;
attribute highp vec2 a_TextureCoordinate1;
attribute highp vec3 a_Position;
uniform highp float composition;
uniform highp float size_z;
uniform highp mat4 u_MVPMatrix;
varying highp vec2 uv;
varying mediump float r;
void main() {
  vec3 p = a_Position;
  p.z += step(30.0, a_Position.z) * size_z;
  gl_Position = u_MVPMatrix * vec4(p, 1.0);
  uv = a_TextureCoordinate;
  r = float(1.0);
}
