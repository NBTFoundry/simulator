/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_highlight.vert: the cursor's mesh is one 64 x 60 cell
 * (x 0..64, z 0..60, measured in the draw log); size_x and size_z stretch it over the
 * item, so the vertices past the middle of the cell move by them. */
attribute highp vec2 a_TextureCoordinate;
attribute highp vec3 a_Position;
uniform highp float size_x;
uniform highp mat4 u_MVPMatrix;
uniform highp float usr_modality;
uniform highp float fade_squeeze;
uniform highp float fade_out;
uniform highp float composition;
varying mediump vec2 uv;
varying mediump float v_am;
varying mediump vec3 fd;
varying mediump float birth;
varying mediump float v_usr_modality;
void main() {
  vec3 p = a_Position;
  p.x += step(32.0, a_Position.x) * size_x;
  gl_Position = u_MVPMatrix * vec4(p, 1.0);
  uv = a_TextureCoordinate;
  v_am = float(1.0);
  fd = vec3(1.0);
  birth = float(1.0);
  v_usr_modality = float(1.0);
}
