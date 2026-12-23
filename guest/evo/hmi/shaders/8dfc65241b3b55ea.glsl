/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's pad mat_highlight.vert: the mesh is one small cell (the draw log measures
 * it); size_x stretches it along the tile. */
attribute highp vec2 a_TextureCoordinate;
uniform highp float size_x;
uniform highp float composition;
varying highp vec2 uv;
varying mediump float birth;
attribute highp vec3 a_Position;
uniform highp mat4 u_MVPMatrix;
void main() {
  vec3 p = a_Position;
  p.x += step(32.0, a_Position.x) * size_x;
  gl_Position = u_MVPMatrix * vec4(p, 1.0);
  uv = a_TextureCoordinate;
  birth = 1.0;
}
