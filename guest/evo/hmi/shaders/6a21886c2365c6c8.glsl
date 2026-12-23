/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's pad mat_bg.vert: the mesh is one small cell (the draw log measures
 * it); size_x and size_z stretch it over the tile. */
attribute highp vec2 a_TextureCoordinate;
uniform highp float size_x;
uniform highp float size_z;
uniform highp vec3 CO_BG_L;
uniform highp vec3 CO_BG_R;
uniform highp vec3 CO_BG_TOUCH;
uniform highp float usr_modality;
uniform highp float pressed;
varying highp vec2 uv;
varying highp vec3 mixed_co;
varying mediump float v_usr_modality;
varying highp vec3 fd;
attribute highp vec3 a_Position;
uniform highp mat4 u_MVPMatrix;
void main() {
  vec3 p = a_Position;
  p.x += step(32.0, a_Position.x) * size_x;
  p.z += step(30.0, a_Position.z) * size_z;
  gl_Position = u_MVPMatrix * vec4(p, 1.0);
  uv = a_TextureCoordinate;
  mixed_co = mix(CO_BG_L, CO_BG_R, step(32.0, a_Position.x));
  v_usr_modality = 0.0;
  fd = vec3(1.0);
}
