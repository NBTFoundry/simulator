/* SPDX-License-Identifier: MPL-2.0 */
/* The SDK's command runner serves one program: it remembers that program's vertex arrays.
 * Here every window has a program of its own, so each has its own memory of them. */
#ifndef NBT_SIM_GL_CLIENT_H
#define NBT_SIM_GL_CLIENT_H

struct GlClient;

/* Before and after a program's batch: its arrays go into the runner and back out. */
void glclient_swap(struct GlClient *client);
struct GlClient *glclient_new(void); /* NULL: no memory */
void glclient_free(struct GlClient *client);

#endif
