/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_frame4.vert: the cursor's mesh is one 64 x 60 cell
 * (x 0..64, z 0..60, measured in the draw log); size_x and size_z stretch it over the
 * item, so the vertices past the middle of the cell move by them. */
attribute highp vec2 a_TextureCoordinate;
attribute highp vec2 a_TextureCoordinate1;
attribute highp vec3 a_Position;
uniform highp float size_x;
uniform highp float size_z;
uniform highp mat4 u_MVPMatrix;
uniform highp float cursor_link;
uniform highp float pressed;
uniform highp float fade_squeeze;
uniform highp float fade_out;
uniform highp float composition;
varying highp vec2 uv;
varying highp vec3 mixed_co;
varying mediump float v_cursor_link;
varying mediump float birth;
varying highp vec3 fd;
void main() {
  vec3 p = a_Position;
  p.x += step(32.0, a_Position.x) * size_x;
  p.z += step(30.0, a_Position.z) * size_z;
  gl_Position = u_MVPMatrix * vec4(p, 1.0);
  uv = a_TextureCoordinate;
  mixed_co = vec3(1.0);
  v_cursor_link = float(1.0);
  birth = float(1.0);
  fd = vec3(1.0);
}
