/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's vehicle M_CAR_MGRO_GROUND: the ground below the car.
 * Its picture packs masks in its channels; the car's shadow: alpha channel. */
precision mediump float;
uniform lowp sampler2D tex0;
uniform mediump float u_Opacity;
varying mediump vec2 uv;
void main() {
  gl_FragColor = vec4(0.0, 0.0, 0.0, texture2D(tex0, uv).a * u_Opacity);
}
