/* SPDX-License-Identifier: MPL-2.0 */
/* The guest's GL objects and state in a file, for a snapshot of the unit: the unit's memory
 * holds their names only, the objects are the driver's, here. Restored under the same names. */
#ifndef NBT_SIM_GL_SNAPSHOT_H
#define NBT_SIM_GL_SNAPSHOT_H

#include <GLES2/gl2.h>
#include <zlib.h>

/* The compositor's own objects among the guest's (one share group). */
struct GlSnapOwn {
    GLuint texture;
    GLuint program;
    GLuint framebuffer;
};

/* Before each glLinkProgram: a program's shaders may be gone by the time of a snapshot. */
void glsnap_linking(GLuint program);

/* With the compositor's context current: what all contexts share. 0, or -1. */
int glsnap_save_shared(gzFile f, const struct GlSnapOwn *own);
/* Into a new share group, with nothing but the compositor's own objects in it. */
int glsnap_load_shared(gzFile f);

/* With a guest's context current (a new one to load into): its framebuffers and state.
 * `own_framebuffer`: the compositor's when the driver shares framebuffers among contexts (Mesa
 * does), else 0. */
int glsnap_save_context(gzFile f, GLuint own_framebuffer);
int glsnap_load_context(gzFile f);

int glsnap_put(gzFile f, const void *data, size_t bytes);
int glsnap_get(gzFile f, void *data, size_t bytes);

/* Why the last call failed. */
const char *glsnap_error(void);

#endif
