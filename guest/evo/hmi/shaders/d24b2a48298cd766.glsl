/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's panel mat_list_shadow.
 * Its picture packs masks in its channels; the list's shadow: green channel. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump float intensity;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(0.0, 0.0, 0.0, texture2D(t, uv).g * intensity * opacity);
}
