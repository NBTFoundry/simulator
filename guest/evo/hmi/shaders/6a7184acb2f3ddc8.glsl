/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's scrollbar mat_bar.vert: the bar's mesh is as long as the whole track
 * (z -232..232, measured in the draw log); bar_size is the part of the list shown, and
 * scroll_position goes from 1 (the start, up) to -1. */
attribute highp vec3 a_Position;
attribute highp vec2 a_TextureCoordinate;
uniform highp mat4 u_MVPMatrix;
uniform highp float bar_size;
uniform highp float scroll_position;
varying highp vec2 uvCoord;
void main() {
  vec3 p = a_Position;
  p.z = p.z * bar_size + scroll_position * (1.0 - bar_size) * 232.0;
  gl_Position = u_MVPMatrix * vec4(p, 1.0);
  uvCoord = a_TextureCoordinate;
}
