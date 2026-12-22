/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's vehicle M_CAR_MLIF_LIGHTFRONT: the headlights' inside, unlit.
 * Its picture packs a bump map in red and green and the reflectors' shine in blue. */
precision mediump float;
uniform lowp sampler2D tex1;
uniform highp vec3 diffColor;
uniform highp vec3 specColor;
varying highp vec2 varCoord;
void main() {
  vec4 m = texture2D(tex1, varCoord);
  float shine = clamp(abs(m.r - 0.5) + abs(m.g - 0.5) + m.b, 0.0, 1.0);
  gl_FragColor = vec4(diffColor + specColor * (0.08 + 0.7 * shine), 1.0);
}
