/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room libGLESv2_CM.so for the simulator's original NBT target: the three
 * calls NBT Manager's display probe makes. The unit's GLES 2 compiles no
 * shader, so nothing else of GL is used there; glClear fills the current
 * draw surface (libegl_kd.c).
 */
#define GL_COLOR_BUFFER_BIT 0x4000u

void sim_egl_clear(float red, float green, float blue);

static float g_red, g_green, g_blue;

void glClearColor(float red, float green, float blue, float alpha)
{
    (void)alpha;
    g_red = red < 0 ? 0 : red > 1 ? 1 : red;
    g_green = green < 0 ? 0 : green > 1 ? 1 : green;
    g_blue = blue < 0 ? 0 : blue > 1 ? 1 : blue;
}

void glClear(unsigned mask)
{
    if (mask & GL_COLOR_BUFFER_BIT) {
        sim_egl_clear(g_red, g_green, g_blue);
    }
}

void glFinish(void)
{
}
