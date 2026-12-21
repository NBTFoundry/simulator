/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_frame.
 * Its picture packs masks in its channels; frame outlines, one per channel: blue (the outer one). */
precision mediump float;
uniform lowp sampler2D t0;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(0.75, 0.75, 0.75, texture2D(t0, uv).b * 0.3 * opacity);
}
