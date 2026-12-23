/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's pad mat_bg.
 * Its picture packs masks in its channels; the chosen tile's ground, darker at its top: blue channel. */
precision mediump float;
uniform lowp sampler2D t0;
varying mediump vec3 mixed_co;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(mixed_co * texture2D(t0, uv).b, opacity);
}
