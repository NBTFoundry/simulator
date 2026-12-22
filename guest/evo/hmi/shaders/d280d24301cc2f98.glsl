/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's panel mat_popup_bg.
 * Its picture packs masks in its channels; a popup's ground: its grain in red, its shading in blue.
 * shd is the colour its vertex stage hands on. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump float opacity;
varying mediump vec2 uv;
varying mediump vec3 shd;
void main() {
  vec4 m = texture2D(t, uv);
  gl_FragColor = vec4(shd * m.r * (0.8 + 0.4 * m.b), 0.97 * opacity);
}
