/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's Text_fragment.shd: text.
 * The glyph picture is a luminance one, its value the coverage; the colour comes from the vertex stage. */
precision mediump float;
uniform lowp sampler2D tex0;
uniform lowp float u_opacity;
varying mediump vec2 vTexCoord;
varying highp float fFading;
varying lowp vec4 vColor;
void main() {
  gl_FragColor = vec4(vColor.rgb, vColor.a * texture2D(tex0, vTexCoord).r * u_opacity);
}
