/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_highlight_seeall.vert: the mesh is one small cell (the draw log measures
 * it); size_x stretches it along the tile. */
attribute highp vec2 a_TextureCoordinate;
uniform highp float size_x;
uniform highp float usr_modality;
uniform highp float composition;
varying mediump vec2 uv;
varying mediump float v_am;
varying mediump float v_usr_modality;
varying mediump vec3 fd;
varying mediump float birth;
attribute highp vec3 a_Position;
uniform highp mat4 u_MVPMatrix;
void main() {
  vec3 p = a_Position;
  p.x += step(32.0, a_Position.x) * size_x;
  gl_Position = u_MVPMatrix * vec4(p, 1.0);
  uv = a_TextureCoordinate;
  v_am = 1.0;
  v_usr_modality = 0.0;
  fd = vec3(1.0);
  birth = 1.0;
}
