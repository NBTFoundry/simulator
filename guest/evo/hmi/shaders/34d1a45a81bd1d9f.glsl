/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's background mat_subline.
 * Its picture packs masks in its channels; a thin line, its shape in the alpha channel. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump vec3 CO;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(CO, texture2D(t, uv).a * opacity);
}
