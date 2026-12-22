/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's scrollbar mat_bar.
 * Its picture packs masks in its channels; the bar: its core in blue, a wider glow in green. */
precision mediump float;
uniform lowp sampler2D tex0;
uniform mediump vec3 CO_BAR;
uniform mediump float opacity;
varying highp vec2 uvCoord;
void main() {
  vec4 m = texture2D(tex0, vec2(uvCoord.x, 0.5));
  gl_FragColor = vec4(CO_BAR, max(m.b, 0.3 * m.g) * opacity);
}
