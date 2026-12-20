/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room QNX 6.5 /dev/pci resource manager for QEMU ARMv7 "-M virt,highmem=off".
 *
 * Exposes QEMU's 32-bit PCIe ECAM window (0x3f000000, Bus 0) and standard
 * GIC INTx interrupt routing so unmodified QNX PCI drivers (such as
 * devnp-e1000.so) and ivshmem-probe work transparently.
 */
#include <errno.h>
#include <fcntl.h>
#include <hw/pci.h>
#include <inttypes.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/dispatch.h>
#include <sys/iofunc.h>
#include <sys/iomsg.h>
#include <sys/mman.h>
#include <sys/neutrino.h>
#include <sys/pci_serv.h>
#include <sys/resmgr.h>
#include <unistd.h>

#define VIRT_ECAM_BASE      0x3f000000u
#define VIRT_ECAM_SIZE      0x00100000u /* 1 MiB covers Bus 0 (32 dev x 8 func x 4 KiB) */
#define VIRT_PCI_IO_CPU     0x3eff0000u
#define VIRT_PCI_IO_SIZE    0x00010000u
#define VIRT_PCI_MEM_BASE   0x10000000u
#define VIRT_PCI_MEM_END    0x3efeffffu
#define VIRT_GIC_SPI_BASE   32u
#define VIRT_PCIE_SPI_FIRST 3u

#ifndef _IOMGR_PCI
#define _IOMGR_PCI          0x000du
#endif

static volatile uint8_t *g_ecam = NULL;
static uint32_t g_num_devices = 0;

static volatile uint8_t *ecam_ptr(unsigned bus, unsigned devfunc, unsigned offset)
{
    if (bus != 0 || devfunc > 0xffu || offset >= 0x1000u) {
        return NULL;
    }
    return g_ecam + ((devfunc & 0xffu) << 12) + offset;
}

static uint32_t ecam_read(unsigned bus, unsigned devfunc, unsigned offset, unsigned size)
{
    volatile uint8_t *p = ecam_ptr(bus, devfunc, offset);
    if (!p || offset + size > 0x1000u) {
        return 0xffffffffu;
    }
    if (size == 1) {
        return *p;
    }
    if (size == 2 && !(offset & 1u)) {
        return *(volatile uint16_t *)p;
    }
    if (size == 4 && !(offset & 3u)) {
        return *(volatile uint32_t *)p;
    }
    {
        uint32_t v = 0;
        unsigned i;
        for (i = 0; i < size; i++) {
            v |= ((uint32_t)p[i]) << (i * 8u);
        }
        return v;
    }
}

static void ecam_write(unsigned bus, unsigned devfunc, unsigned offset, unsigned size, uint32_t val)
{
    volatile uint8_t *p = ecam_ptr(bus, devfunc, offset);
    if (!p || offset + size > 0x1000u) {
        return;
    }
    if (size == 1) {
        *p = (uint8_t)val;
    } else if (size == 2 && !(offset & 1u)) {
        *(volatile uint16_t *)p = (uint16_t)val;
    } else if (size == 4 && !(offset & 3u)) {
        *(volatile uint32_t *)p = val;
    } else {
        unsigned i;
        for (i = 0; i < size; i++) {
            p[i] = (uint8_t)(val >> (i * 8u));
        }
    }
}

static int device_present(unsigned bus, unsigned devfunc)
{
    uint16_t vid = (uint16_t)ecam_read(bus, devfunc, 0x00, 2);
    return (vid != 0x0000u && vid != 0xffffu);
}

static uint32_t read_class24(unsigned bus, unsigned devfunc)
{
    uint32_t cc = ecam_read(bus, devfunc, 0x08, 4);
    return cc >> 8; /* bits 31..8: base class, subclass, prog-if */
}

static uint32_t virt_map_irq(unsigned devfunc, unsigned intpin)
{
    unsigned dev = PCI_DEVNO(devfunc);
    if (intpin < 1u || intpin > 4u) {
        return 0;
    }
    return VIRT_GIC_SPI_BASE + VIRT_PCIE_SPI_FIRST + ((dev + (intpin - 1u)) % 4u);
}

static int scan_bus0(int verbose)
{
    unsigned dev;
    unsigned func;
    int count = 0;

    for (dev = 0; dev < 32u; dev++) {
        for (func = 0; func < 8u; func++) {
            unsigned devfunc = PCI_DEVFUNC(dev, func);
            uint16_t vid, did;
            uint32_t cls, bar0, irq;
            uint8_t intpin, hdr;

            if (!device_present(0, devfunc)) {
                if (func == 0) {
                    break;
                }
                continue;
            }
            vid = (uint16_t)ecam_read(0, devfunc, 0x00, 2);
            did = (uint16_t)ecam_read(0, devfunc, 0x02, 2);
            cls = read_class24(0, devfunc);
            bar0 = ecam_read(0, devfunc, 0x10, 4);
            intpin = (uint8_t)ecam_read(0, devfunc, 0x3d, 1);
            hdr = (uint8_t)ecam_read(0, devfunc, 0x0e, 1);
            irq = virt_map_irq(devfunc, intpin);
            if (irq != 0) {
                ecam_write(0, devfunc, 0x3c, 1, irq);
            }
            if (cls == 0x0c0320u && (bar0 & ~0xfu) != 0 && irq != 0) {
                FILE *ef = fopen("/dev/shmem/ehci.args", "w");
                if (ef) {
                    fprintf(ef, "ioport=0x%x,irq=%u\n", bar0 & ~0xfu, irq);
                    fclose(ef);
                }
            }
            if (verbose) {
                fprintf(stderr,
                        "pci-virt: 00:%02x.%u %04x:%04x class=%06x bar0=0x%08x pin=%u irq=%u\n",
                        dev, func, vid, did, cls, bar0, intpin, irq);
            }
            count++;
            if (func == 0 && !(hdr & 0x80u)) {
                break;
            }
        }
    }
    return count;
}

static int find_matching(uint32_t flags, uint16_t vid_match, uint16_t did_match,
                         uint32_t cls_match, unsigned bus_match, unsigned df_match,
                         unsigned index, unsigned *out_bus, unsigned *out_df)
{
    unsigned dev, func;
    unsigned seen = 0;

    if ((flags & PCI_SEARCH_MASK) == PCI_SEARCH_BUSDEV) {
        if (bus_match == 0 && device_present(bus_match, df_match) && index == 0) {
            *out_bus = bus_match;
            *out_df = df_match;
            return PCI_SUCCESS;
        }
        return PCI_DEVICE_NOT_FOUND;
    }

    for (dev = 0; dev < 32u; dev++) {
        for (func = 0; func < 8u; func++) {
            unsigned df = PCI_DEVFUNC(dev, func);
            uint16_t vid, did;
            uint32_t cls;
            uint8_t hdr;
            int match = 0;

            if (!device_present(0, df)) {
                if (func == 0) {
                    break;
                }
                continue;
            }
            vid = (uint16_t)ecam_read(0, df, 0x00, 2);
            did = (uint16_t)ecam_read(0, df, 0x02, 2);
            cls = read_class24(0, df);
            hdr = (uint8_t)ecam_read(0, df, 0x0e, 1);

            switch (flags & PCI_SEARCH_MASK) {
            case 0:
            case PCI_SEARCH_VENDEV:
                match = (vid_match == 0xffffu || vid == vid_match) &&
                        (did_match == 0xffffu || did == did_match);
                break;
            case PCI_SEARCH_VEND:
                match = (vid_match == 0xffffu || vid == vid_match);
                break;
            case PCI_SEARCH_CLASS:
                match = (cls == (cls_match & 0x00ffffffu));
                break;
            default:
                match = 0;
                break;
            }
            if (match) {
                if (seen == index) {
                    *out_bus = 0;
                    *out_df = df;
                    return PCI_SUCCESS;
                }
                seen++;
            }
            if (func == 0 && !(hdr & 0x80u)) {
                break;
            }
        }
    }
    return PCI_DEVICE_NOT_FOUND;
}

static void fill_dev_info(unsigned bus, unsigned df, uint32_t flags, struct pci_dev_info *info)
{
    uint16_t orig_cmd;
    uint8_t hdr_type;
    int i, nbars;
    uint8_t intpin;
    uint32_t irq;

    memset(info, 0, sizeof(*info));
    info->VendorId = (uint16_t)ecam_read(bus, df, 0x00, 2);
    info->DeviceId = (uint16_t)ecam_read(bus, df, 0x02, 2);
    info->Revision = (uint8_t)ecam_read(bus, df, 0x08, 1);
    info->Class = read_class24(bus, df);
    info->SubsystemVendorId = (uint16_t)ecam_read(bus, df, 0x2c, 2);
    info->SubsystemId = (uint16_t)ecam_read(bus, df, 0x2e, 2);
    info->BusNumber = (uint8_t)bus;
    info->DevFunc = (uint8_t)df;

    intpin = (uint8_t)ecam_read(bus, df, 0x3d, 1);
    irq = ecam_read(bus, df, 0x3c, 1);
    if (irq == 0 || irq == 0xffu) {
        irq = virt_map_irq(df, intpin);
        if (irq != 0) {
            ecam_write(bus, df, 0x3c, 1, irq);
        }
    }
    info->Irq = irq;

    info->CpuIoTranslation = VIRT_PCI_IO_CPU;
    info->CpuMemTranslation = 0;
    info->CpuIsaTranslation = 0;
    info->CpuBmstrTranslation = 0;
    info->BusIoStart = VIRT_PCI_IO_CPU;
    info->BusIoEnd = VIRT_PCI_IO_CPU + VIRT_PCI_IO_SIZE - 1u;
    info->BusMemStart = VIRT_PCI_MEM_BASE;
    info->BusMemEnd = VIRT_PCI_MEM_END;

    hdr_type = (uint8_t)(ecam_read(bus, df, 0x0e, 1) & 0x7fu);
    nbars = (hdr_type == 0) ? 6 : 2;
    orig_cmd = (uint16_t)ecam_read(bus, df, 0x04, 2);

    ecam_write(bus, df, 0x04, 2, (uint16_t)(orig_cmd & ~(PCI_COMMAND_IO_ENABLE | PCI_COMMAND_MEM_ENABLE)));
    for (i = 0; i < nbars; i++) {
        unsigned reg = 0x10u + (unsigned)i * 4u;
        uint32_t orig_lo = ecam_read(bus, df, reg, 4);
        uint32_t mask_lo;

        ecam_write(bus, df, reg, 4, 0xffffffffu);
        mask_lo = ecam_read(bus, df, reg, 4);
        ecam_write(bus, df, reg, 4, orig_lo);

        if (mask_lo == 0 || mask_lo == 0xffffffffu) {
            continue;
        }
        if (PCI_IS_IO(orig_lo)) {
            uint32_t sz = (~(mask_lo & ~0x3u) + 1u) & 0xffffu;
            uint32_t base = orig_lo & ~0x3u;
            info->PciBaseAddress[i] = orig_lo;
            info->CpuBaseAddress[i] = (uint64_t)(VIRT_PCI_IO_CPU + base) | (orig_lo & 0x3u);
            info->BaseAddressSize[i] = sz;
        } else if (PCI_IS_MMAP64(orig_lo) && i + 1 < nbars) {
            unsigned reg_hi = reg + 4u;
            uint32_t orig_hi = ecam_read(bus, df, reg_hi, 4);
            uint32_t mask_hi;
            uint64_t full_base = ((uint64_t)orig_hi << 32) | (uint64_t)(orig_lo & ~0xfu);
            uint64_t full_mask;
            uint64_t sz64;

            ecam_write(bus, df, reg_hi, 4, 0xffffffffu);
            mask_hi = ecam_read(bus, df, reg_hi, 4);
            ecam_write(bus, df, reg_hi, 4, orig_hi);

            full_mask = ((uint64_t)mask_hi << 32) | (uint64_t)(mask_lo & ~0xfu);
            sz64 = (~full_mask) + 1ULL;
            info->PciBaseAddress[i] = full_base | (orig_lo & 0xfu);
            info->CpuBaseAddress[i] = full_base | (orig_lo & 0xfu);
            info->BaseAddressSize[i] = (sz64 > 0xffffffffULL) ? 0xffffffffu : (uint32_t)sz64;
            i++; /* skip upper 32-bit half */
        } else {
            uint32_t sz = ~(mask_lo & ~0xfu) + 1u;
            info->PciBaseAddress[i] = orig_lo;
            info->CpuBaseAddress[i] = orig_lo;
            info->BaseAddressSize[i] = sz;
        }
    }

    if (flags & (PCI_MASTER_ENABLE | PCI_INIT_ALL | PCI_HW_INIT)) {
        orig_cmd |= (PCI_COMMAND_MEM_ENABLE | PCI_COMMAND_IO_ENABLE | PCI_COMMAND_MASTER_ENABLE);
    }
    if (flags & (PCI_INIT_IRQ | PCI_INIT_ALL | PCI_HW_INIT)) {
        orig_cmd &= (uint16_t)~0x0400u; /* Clear PCI Command INTx Disable */
    }
    ecam_write(bus, df, 0x04, 2, orig_cmd);
}

static uintptr_t make_handle(unsigned bus, unsigned df)
{
    return (uintptr_t)(0x10000u | ((bus & 0xffu) << 8) | (df & 0xffu));
}

static int parse_handle(void *handle, unsigned *bus, unsigned *df)
{
    uintptr_t h = (uintptr_t)handle;
    if ((h & 0xffff0000u) != 0x10000u) {
        return -1;
    }
    *bus = (unsigned)((h >> 8) & 0xffu);
    *df = (unsigned)(h & 0xffu);
    return device_present(*bus, *df) ? 0 : -1;
}

static int do_cfg_read(unsigned bus, unsigned df, unsigned offset, unsigned count,
                       unsigned size, uint8_t *buf)
{
    unsigned i;
    if (!device_present(bus, df)) {
        return PCI_DEVICE_NOT_FOUND;
    }
    if ((size != 1 && size != 2 && size != 4) ||
        (size_t)count * size > sizeof(((struct _pci_config *)0)->buffer)) {
        return PCI_BAD_REGISTER_NUMBER;
    }
    for (i = 0; i < count; i++) {
        uint32_t val = ecam_read(bus, df, offset + i * size, size);
        memcpy(buf + i * size, &val, size);
    }
    return PCI_SUCCESS;
}

static int do_cfg_write(unsigned bus, unsigned df, unsigned offset, unsigned count,
                        unsigned size, const uint8_t *buf)
{
    unsigned i;
    if (!device_present(bus, df)) {
        return PCI_DEVICE_NOT_FOUND;
    }
    if ((size != 1 && size != 2 && size != 4) ||
        (size_t)count * size > sizeof(((struct _pci_config *)0)->buffer)) {
        return PCI_BAD_REGISTER_NUMBER;
    }
    for (i = 0; i < count; i++) {
        uint32_t val = 0;
        memcpy(&val, buf + i * size, size);
        ecam_write(bus, df, offset + i * size, size, val);
    }
    return PCI_SUCCESS;
}

static int pci_io_msg(resmgr_context_t *ctp, io_msg_t *io_msg, RESMGR_OCB_T *ocb)
{
    struct _pci_message msg;
    int got;
    unsigned bus = 0, df = 0;
    unsigned size;

    (void)ocb;
    if (io_msg->i.type != _IO_MSG || io_msg->i.mgrid != _IOMGR_PCI) {
        return ENOSYS;
    }

    memset(&msg, 0, sizeof(msg));
    got = resmgr_msgread(ctp, &msg, sizeof(msg), 0);
    if (got < (int)(offsetof(struct _pci_message, msg))) {
        return EINVAL;
    }

    msg.rep_hdr.reply_status = PCI_UNSUPPORTED_FUNCT;
    msg.rep_hdr.reply_length = 0;

    switch ((PCI_FUNCS)msg.msg_hdr.i.subtype) {
    case IOM_PCI_BIOS_PRESENT:
        msg.msg.present.lastbus = 0;
        msg.msg.present.version = 0x0210u;
        msg.msg.present.hardware = 1;
        msg.rep_hdr.reply_status = PCI_SUCCESS;
        msg.rep_hdr.reply_length = sizeof(msg.msg.present);
        break;

    case IOM_PCI_GET_VERSION:
        msg.msg.version.version = 0x0210u;
        msg.msg.version.numdevices = (uint16_t)g_num_devices;
        msg.rep_hdr.reply_status = PCI_SUCCESS;
        msg.rep_hdr.reply_length = sizeof(msg.msg.version);
        break;

    case IOM_PCI_FIND_DEVICE:
        msg.rep_hdr.reply_status = (ulong_t)find_matching(
            PCI_SEARCH_VENDEV, msg.msg.device.vendorid, msg.msg.device.deviceid,
            0, 0, 0, msg.msg.device.index, &bus, &df);
        if (msg.rep_hdr.reply_status == PCI_SUCCESS) {
            msg.msg.device.busnum = bus;
            msg.msg.device.devfuncnum = df;
        }
        msg.rep_hdr.reply_length = sizeof(msg.msg.device);
        break;

    case IOM_PCI_FIND_CLASS:
        msg.rep_hdr.reply_status = (ulong_t)find_matching(
            PCI_SEARCH_CLASS, 0, 0, msg.msg.class.class,
            0, 0, msg.msg.class.index, &bus, &df);
        if (msg.rep_hdr.reply_status == PCI_SUCCESS) {
            msg.msg.class.busnum = bus;
            msg.msg.class.devfuncnum = df;
        }
        msg.rep_hdr.reply_length = sizeof(msg.msg.class);
        break;

    case IOM_PCI_READ_CONFIG_BYTE:
    case IOM_PCI_READ_CONFIG_WORD:
    case IOM_PCI_READ_CONFIG_DWORD:
        size = (msg.msg_hdr.i.subtype == IOM_PCI_READ_CONFIG_BYTE) ? 1u :
               (msg.msg_hdr.i.subtype == IOM_PCI_READ_CONFIG_WORD) ? 2u : 4u;
        msg.rep_hdr.reply_status = (ulong_t)do_cfg_read(
            msg.msg.config.bus, msg.msg.config.devfunc, msg.msg.config.offset,
            msg.msg.config.count, size, msg.msg.config.buffer);
        msg.rep_hdr.reply_length = sizeof(msg.msg.config);
        break;

    case IOM_PCI_WRITE_CONFIG_BYTE:
    case IOM_PCI_WRITE_CONFIG_WORD:
    case IOM_PCI_WRITE_CONFIG_DWORD:
        size = (msg.msg_hdr.i.subtype == IOM_PCI_WRITE_CONFIG_BYTE) ? 1u :
               (msg.msg_hdr.i.subtype == IOM_PCI_WRITE_CONFIG_WORD) ? 2u : 4u;
        msg.rep_hdr.reply_status = (ulong_t)do_cfg_write(
            msg.msg.config.bus, msg.msg.config.devfunc, msg.msg.config.offset,
            msg.msg.config.count, size, msg.msg.config.buffer);
        msg.rep_hdr.reply_length = sizeof(msg.msg.config);
        break;

    case IOM_PCI_READ_CONFIG_HANDLE:
        if (parse_handle(msg.msg.config_hdl.handle, &bus, &df) != 0) {
            msg.rep_hdr.reply_status = PCI_DEVICE_NOT_FOUND;
        } else {
            msg.rep_hdr.reply_status = (ulong_t)do_cfg_read(
                bus, df, msg.msg.config_hdl.offset, msg.msg.config_hdl.count,
                (unsigned)msg.msg.config_hdl.size, msg.msg.config_hdl.buffer);
        }
        msg.rep_hdr.reply_length = sizeof(msg.msg.config_hdl);
        break;

    case IOM_PCI_WRITE_CONFIG_HANDLE:
        if (parse_handle(msg.msg.config_hdl.handle, &bus, &df) != 0) {
            msg.rep_hdr.reply_status = PCI_DEVICE_NOT_FOUND;
        } else {
            msg.rep_hdr.reply_status = (ulong_t)do_cfg_write(
                bus, df, msg.msg.config_hdl.offset, msg.msg.config_hdl.count,
                (unsigned)msg.msg.config_hdl.size, msg.msg.config_hdl.buffer);
        }
        msg.rep_hdr.reply_length = sizeof(msg.msg.config_hdl);
        break;

    case IOM_PCI_ATTACH_DEVICE: {
        struct pci_dev_info *in = &msg.msg.lock.configbuffer;
        if (msg.msg.lock.handle != NULL) {
            if (parse_handle(msg.msg.lock.handle, &bus, &df) != 0) {
                msg.rep_hdr.reply_status = PCI_DEVICE_NOT_FOUND;
            } else {
                fill_dev_info(bus, df, msg.msg.lock.flags, in);
                msg.rep_hdr.reply_status = PCI_SUCCESS;
            }
        } else {
            msg.rep_hdr.reply_status = (ulong_t)find_matching(
                msg.msg.lock.flags, in->VendorId, in->DeviceId, in->Class,
                in->BusNumber, in->DevFunc, msg.msg.lock.idx, &bus, &df);
            if (msg.rep_hdr.reply_status == PCI_SUCCESS) {
                fill_dev_info(bus, df, msg.msg.lock.flags, in);
                msg.msg.lock.handle = (void *)make_handle(bus, df);
            }
        }
        msg.rep_hdr.reply_length = sizeof(msg.msg.lock);
        break;
    }

    case IOM_PCI_DETACH_DEVICE:
        if (parse_handle(msg.msg.unlock.handle, &bus, &df) != 0) {
            msg.rep_hdr.reply_status = PCI_DEVICE_NOT_FOUND;
        } else {
            msg.rep_hdr.reply_status = PCI_SUCCESS;
        }
        msg.rep_hdr.reply_length = sizeof(msg.msg.unlock);
        break;

    case IOM_PCI_MAP_ADDRESS:
        msg.msg.map.cpuaddr = msg.msg.map.pciaddr;
        msg.rep_hdr.reply_status = PCI_SUCCESS;
        msg.rep_hdr.reply_length = sizeof(msg.msg.map);
        break;

    case IOM_PCI_MAP_IRQ: {
        uint32_t irq = virt_map_irq(msg.msg.map_irq.devfunc, msg.msg.map_irq.intpin);
        if (irq != 0) {
            ecam_write(msg.msg.map_irq.bus, msg.msg.map_irq.devfunc, 0x3c, 1, irq);
            msg.msg.map_irq.intno = (ushort_t)irq;
        }
        msg.rep_hdr.reply_status = PCI_SUCCESS;
        msg.rep_hdr.reply_length = sizeof(msg.msg.map_irq);
        break;
    }

    case IOM_PCI_RESCAN_BUS:
        g_num_devices = (uint32_t)scan_bus0(0);
        msg.rep_hdr.reply_status = PCI_SUCCESS;
        break;

    default:
        msg.rep_hdr.reply_status = PCI_UNSUPPORTED_FUNCT;
        break;
    }

    MsgReply(ctp->rcvid, EOK, &msg, sizeof(msg));
    return _RESMGR_NOREPLY;
}

int main(int argc, char **argv)
{
    resmgr_attr_t rattr;
    resmgr_connect_funcs_t cfuncs;
    resmgr_io_funcs_t ifuncs;
    iofunc_attr_t attr;
    dispatch_t *dpp;
    dispatch_context_t *ctp;
    int id;

    (void)argc;
    (void)argv;

    if (ThreadCtl(_NTO_TCTL_IO, 0) == -1) {
        perror("pci-virt: ThreadCtl(_NTO_TCTL_IO)");
        return 1;
    }

    g_ecam = (volatile uint8_t *)mmap_device_memory(
        NULL, VIRT_ECAM_SIZE, PROT_READ | PROT_WRITE | PROT_NOCACHE, 0, VIRT_ECAM_BASE);
    if (g_ecam == MAP_FAILED) {
        perror("pci-virt: mmap_device_memory(ECAM)");
        return 1;
    }

    g_num_devices = (uint32_t)scan_bus0(1);
    fprintf(stderr, "pci-virt: ready on /dev/pci (%u devices)\n", g_num_devices);

    dpp = dispatch_create();
    if (!dpp) {
        perror("pci-virt: dispatch_create");
        return 1;
    }

    memset(&rattr, 0, sizeof(rattr));
    rattr.nparts_max = 1;
    rattr.msg_max_size = sizeof(struct _pci_message) + 64u;

    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cfuncs, _RESMGR_IO_NFUNCS, &ifuncs);
    ifuncs.msg = pci_io_msg;
    iofunc_attr_init(&attr, S_IFNAM | 0666, 0, 0);

    id = resmgr_attach(dpp, &rattr, "/dev/pci", _FTYPE_ANY, 0, &cfuncs, &ifuncs, &attr);
    if (id == -1) {
        perror("pci-virt: resmgr_attach(/dev/pci)");
        return 1;
    }

    ctp = dispatch_context_alloc(dpp);
    if (!ctp) {
        perror("pci-virt: dispatch_context_alloc");
        return 1;
    }

    for (;;) {
        ctp = dispatch_block(ctp);
        if (!ctp) {
            perror("pci-virt: dispatch_block");
            return 1;
        }
        dispatch_handler(ctp);
    }
    return 0;
}
