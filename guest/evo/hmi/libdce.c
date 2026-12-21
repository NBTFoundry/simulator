// SPDX-License-Identifier: MPL-2.0
/* libdce.so.1 stand-in: TI's distributed codec engine (the OMAP's hardware video
 * decoder). There is none here: the engine does not open, so no decoder is made.
 * Shared memory for it is plain memory. */
#include <stdlib.h>

void *dce_alloc_shmem(int size)
{
    return calloc(1, size > 0 ? (size_t)size : 1u);
}

void dce_free_shmem(void *ptr)
{
    free(ptr);
}

void *Engine_open(const char *name, void *attrs, int *error)
{
    (void)name;
    (void)attrs;
    if (error) {
        *error = 2; /* Engine_EEXIST's neighbour, "cannot open": any non-zero code */
    }
    return NULL;
}

void Engine_close(void *engine)
{
    (void)engine;
}

void *VIDDEC3_create(void *engine, const char *name, void *params)
{
    (void)engine;
    (void)name;
    (void)params;
    return NULL;
}

int VIDDEC3_control(void *codec, int id, void *dyn_params, void *status)
{
    (void)codec;
    (void)id;
    (void)dyn_params;
    (void)status;
    return -1; /* VIDDEC3_EFAIL */
}

int VIDDEC3_process(void *codec, void *in_bufs, void *out_bufs, void *in_args, void *out_args)
{
    (void)codec;
    (void)in_bufs;
    (void)out_bufs;
    (void)in_args;
    (void)out_args;
    return -1;
}

void VIDDEC3_delete(void *codec)
{
    (void)codec;
}
