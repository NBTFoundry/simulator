/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's vehicle M_CAR_MLFG_LIGHTFOG: the headlights' beams.
 * Its picture packs the beam in its green channel; it thins out along the beam. */
precision mediump float;
uniform lowp sampler2D tex0;
uniform highp float LightOn;
varying highp vec2 varCoord;
void main() {
  float beam = texture2D(tex0, varCoord).g * LightOn * 0.25;
  gl_FragColor = vec4(vec3(0.85, 0.93, 1.0) * beam, beam);
}
