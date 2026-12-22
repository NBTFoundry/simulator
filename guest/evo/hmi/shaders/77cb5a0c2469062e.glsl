/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's panel mat_player_fb_shadow.
 * Its picture packs masks in its channels; the tab column's shadow: green channel. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump float opacity;
varying mediump vec2 uv;
uniform mediump float intensity;
void main() {
  gl_FragColor = vec4(0.0, 0.0, 0.0, texture2D(t, uv).g * intensity * opacity);
}
