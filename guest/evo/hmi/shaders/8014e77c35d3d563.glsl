/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's cursor mat_dotglow (added light).
 * Its picture packs masks in its channels; a soft dot: green channel. */
precision mediump float;
uniform lowp sampler2D t0;
uniform mediump vec3 CO_HL;
uniform mediump float intensity;
uniform mediump float opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(CO_HL * intensity, texture2D(t0, uv).g * opacity);
}
