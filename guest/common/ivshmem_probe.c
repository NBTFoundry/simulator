/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room ivshmem-plain probe via /dev/pci (1af4:1110, BAR2).
 * Shared between ARMv7 NBT EVO and future x86 Original NBT targets.
 */
#include <hw/pci.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/neutrino.h>

#define IVSHMEM_VENDOR 0x1af4u
#define IVSHMEM_DEVICE 0x1110u
#define HOST_MAGIC     0x4e425448u /* "NBTH" */
#define GUEST_MAGIC    0x4e425447u /* "NBTG" */

int main(int argc, char **argv)
{
    int phdl;
    unsigned bus = 0, devfunc = 0;
    struct pci_dev_info info;
    void *dhdl;
    uint64_t bar2;
    uint32_t sz2;
    volatile uint32_t *shm;
    uint32_t seq;
    int check_host = 0;

    if (argc >= 2 && strcmp(argv[1], "--check-host") == 0) {
        check_host = 1;
    }

    if (ThreadCtl(_NTO_TCTL_IO, 0) == -1) {
        perror("ivshmem-probe: ThreadCtl");
        return 1;
    }

    phdl = pci_attach(0);
    if (phdl == -1) {
        perror("ivshmem-probe: pci_attach");
        return 1;
    }

    if (pci_find_device(IVSHMEM_DEVICE, IVSHMEM_VENDOR, 0, &bus, &devfunc) != PCI_SUCCESS) {
        fprintf(stderr, "ivshmem-probe: device %04x:%04x not found\n",
                IVSHMEM_VENDOR, IVSHMEM_DEVICE);
        pci_detach(phdl);
        return 1;
    }

    memset(&info, 0, sizeof(info));
    info.BusNumber = (uint8_t)bus;
    info.DevFunc = (uint8_t)devfunc;
    dhdl = pci_attach_device(NULL, PCI_SEARCH_BUSDEV | PCI_INIT_ALL | PCI_MASTER_ENABLE, 0, &info);
    if (!dhdl) {
        fprintf(stderr, "ivshmem-probe: pci_attach_device failed\n");
        pci_detach(phdl);
        return 1;
    }

    bar2 = info.CpuBaseAddress[2] & ~0xfULL;
    sz2 = info.BaseAddressSize[2];
    if (bar2 == 0 || sz2 < 4096u) {
        fprintf(stderr, "ivshmem-probe: invalid BAR2 addr=0x%llx size=%u\n",
                (unsigned long long)bar2, sz2);
        pci_detach_device(dhdl);
        pci_detach(phdl);
        return 1;
    }

    shm = (volatile uint32_t *)mmap_device_memory(
        NULL, 4096u, PROT_READ | PROT_WRITE | PROT_NOCACHE, 0, (uint64_t)bar2);
    if (shm == MAP_FAILED) {
        perror("ivshmem-probe: mmap_device_memory");
        pci_detach_device(dhdl);
        pci_detach(phdl);
        return 1;
    }

    if (check_host) {
        if (shm[0] != HOST_MAGIC) {
            fprintf(stderr, "ivshmem-probe: expected host magic 0x%08x, got 0x%08x\n",
                    HOST_MAGIC, shm[0]);
            munmap_device_memory((void *)shm, 4096u);
            pci_detach_device(dhdl);
            pci_detach(phdl);
            return 1;
        }
        seq = shm[1];
        shm[2] = GUEST_MAGIC;
        shm[3] = seq ^ 0xa5a55a5au;
        printf("IVSHMEM: PASS bus=%u df=0x%02x bar2=0x%llx size=%u seq=0x%08x reply=0x%08x\n",
               bus, devfunc, (unsigned long long)bar2, sz2, seq, shm[3]);
    } else {
        shm[2] = GUEST_MAGIC;
        shm[3] = shm[1] + 1u;
        printf("IVSHMEM: OK bus=%u df=0x%02x bar2=0x%llx size=%u host=0x%08x\n",
               bus, devfunc, (unsigned long long)bar2, sz2, shm[0]);
    }

    munmap_device_memory((void *)shm, 4096u);
    pci_detach_device(dhdl);
    pci_detach(phdl);
    return 0;
}
