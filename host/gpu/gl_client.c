/* SPDX-License-Identifier: MPL-2.0 */
/* The SDK's runner as it is, with what it remembers of a program's vertex arrays kept per
 * program (gl_client.h): an application's arrays used to stay behind for iDrive, whose draws
 * were then refused, and with them everything after them in the same batch. */
#include "gl_client.h"

#include "gl_runner.c"

struct GlClient {
    __typeof__(client) arrays;
};

void glclient_swap(struct GlClient *c)
{
    __typeof__(client) other;
    memcpy(other, c->arrays, sizeof(other));
    memcpy(c->arrays, client, sizeof(other));
    memcpy(client, other, sizeof(other));
}

struct GlClient *glclient_new(void)
{
    return (struct GlClient *)calloc(1, sizeof(struct GlClient));
}

void glclient_free(struct GlClient *c)
{
    for (unsigned i = 0; c && i < kAttribs; ++i) {
        free(c->arrays[i].data);
    }
    free(c);
}
