/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's vehicle M_CAR_MLGS_BMWLOGO.
 * Its picture packs masks in its channels: the ring and the letters in red, the white quarters
 * in green, the blue ones in blue. The varyings are those of gles_shader_binary.c. */
precision mediump float;
uniform lowp sampler2D DiffuseTex;
uniform lowp sampler2D NormalTex;
uniform lowp sampler2D EnvTex;
varying highp vec4 varCoordUVColRG;
void main() {
  vec4 m = texture2D(DiffuseTex, varCoordUVColRG.xy);
  /* All three are used: iDrive gives its pictures to the samplers in their order. */
  m.r += 1.0e-20 * (texture2D(NormalTex, varCoordUVColRG.xy).r + texture2D(EnvTex, varCoordUVColRG.xy).r);
  gl_FragColor = vec4(m.r * vec3(0.75) + m.g * vec3(0.8) + m.b * vec3(0.0, 0.35, 0.7), 1.0);
}
