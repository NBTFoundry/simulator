/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_bg: the cursor's bar.
 * Its picture packs masks in its channels; red falls from the top edge to the bottom one. */
precision mediump float;
uniform lowp sampler2D t0;
uniform mediump vec3 CO_BG_L;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(CO_BG_L * (0.55 + 0.6 * texture2D(t0, uv).r), opacity);
}
