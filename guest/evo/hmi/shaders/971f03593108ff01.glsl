/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's panel mat_fb_popup_shadow1.
 * Its picture packs masks in its channels; a popup's shadow: blue channel. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(0.0, 0.0, 0.0, texture2D(t, uv).b * opacity);
}
