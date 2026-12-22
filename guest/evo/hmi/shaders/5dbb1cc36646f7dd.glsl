/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's panel mat_fb_bg.
 * Its picture packs masks in its channels; the tab column: its shading in blue, its right edge in green. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump float opacity;
varying mediump vec2 uv;
uniform mediump vec3 CO;
void main() {
  vec4 m = texture2D(t, uv);
  gl_FragColor = vec4(CO * m.b, m.g * opacity);
}
