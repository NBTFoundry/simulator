/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_main_edge_glow3.vert: the mesh is one small cell (the draw log measures
 * it); size_z stretches it along the tile's title, which is x. */
attribute highp vec2 a_TextureCoordinate;
attribute highp vec2 a_TextureCoordinate1;
uniform highp float size_z;
uniform highp float composition;
varying highp vec2 uv;
varying mediump float r;
attribute highp vec3 a_Position;
uniform highp mat4 u_MVPMatrix;
void main() {
  vec3 p = a_Position;
  p.x += step(32.0, a_Position.x) * size_z;
  gl_Position = u_MVPMatrix * vec4(p, 1.0);
  uv = a_TextureCoordinate;
  r = 1.0;
}
