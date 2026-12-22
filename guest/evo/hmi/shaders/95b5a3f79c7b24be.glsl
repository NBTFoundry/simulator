/* SPDX-License-Identifier: MPL-2.0 */
/* In place of the unit's panel mat_fb_popup_edges.
 * Its picture packs masks in its channels; a popup's edges: blue channel. */
precision mediump float;
uniform lowp sampler2D t;
uniform mediump float opacity;
varying mediump vec2 uv;
uniform mediump float intensity;
void main() {
  gl_FragColor = vec4(vec3(intensity), texture2D(t, uv).b * opacity);
}
