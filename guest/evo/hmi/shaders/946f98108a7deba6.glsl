/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_frame_seeall_ZBE.vert: the mesh is one small cell (the draw log measures
 * it); size_x and size_z stretch it over the tile. */
attribute highp vec2 a_TextureCoordinate;
attribute highp vec2 a_TextureCoordinate1;
uniform highp float size_x;
uniform highp float size_z;
uniform highp float cursor_link;
uniform highp float fade_squeeze;
uniform highp float fade_out;
uniform highp float composition;
varying highp vec2 uv;
varying mediump float v_cursor_link;
varying mediump float birth;
varying highp vec3 fd;
attribute highp vec3 a_Position;
uniform highp mat4 u_MVPMatrix;
void main() {
  vec3 p = a_Position;
  p.x += step(32.0, a_Position.x) * size_x;
  p.z += step(30.0, a_Position.z) * size_z;
  gl_Position = u_MVPMatrix * vec4(p, 1.0);
  uv = a_TextureCoordinate;
  v_cursor_link = 1.0;
  birth = 1.0;
  fd = vec3(1.0);
}
