/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_highlight_seeall.
 * Its picture packs masks in its channels; a highlight line: blue channel. */
precision mediump float;
uniform lowp sampler2D t1;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(1.0, 0.8, 0.6, texture2D(t1, uv).b * 0.5 * opacity);
}
