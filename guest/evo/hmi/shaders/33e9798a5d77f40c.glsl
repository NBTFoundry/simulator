/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_frame_seeall_ZBE.
 * Its picture packs masks in its channels; frame outlines: red or green, as the picture has it. */
precision mediump float;
uniform lowp sampler2D t0;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(0.75, 0.75, 0.75, max(texture2D(t0, uv).r, texture2D(t0, uv).g) * 0.3 * opacity);
}
