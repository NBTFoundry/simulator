// SPDX-License-Identifier: MPL-2.0
/* libtilerusr.so.1 stand-in: the OMAP's TILER memory. No physical address is ever
 * used here: the virtual one is returned. */
#include <stdint.h>

uint32_t TilerMem_VirtToPhys(void *ptr)
{
    return (uint32_t)(uintptr_t)ptr;
}
