/* SPDX-License-Identifier: MPL-2.0 */
/*
 * Clean-room LayerManagerControl stand-in (`sim-lmc`) backed by /dev/sim-screen.
 * Matches BMW LayerManagerControl output formatting expected by NBT Manager.
 */
#include <devctl.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "sim_gpu_proto.h"

static uint32_t parse_u32(const char *s)
{
    return (uint32_t)strtoul(s, NULL, 0);
}

static void write_le16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v & 0xffu);
    p[1] = (uint8_t)((v >> 8) & 0xffu);
}

static void write_le32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v & 0xffu);
    p[1] = (uint8_t)((v >> 8) & 0xffu);
    p[2] = (uint8_t)((v >> 16) & 0xffu);
    p[3] = (uint8_t)((v >> 24) & 0xffu);
}

static int cmd_dump_surface(int fd, uint32_t surface_id, const char *out_path)
{
    char shm_name[SIM_GPU_SHM_MAX];
    snprintf(shm_name, sizeof(shm_name), "/sim-dump-%d", (int)getpid());
    shm_unlink(shm_name);
    int sfd = shm_open(shm_name, O_RDWR | O_CREAT | O_TRUNC, 0600);
    if (sfd < 0) {
        perror("sim-lmc: shm_open");
        return 1;
    }
    if (ftruncate(sfd, (off_t)SIM_GPU_CPU_SLOT_SIZE) != 0) {
        perror("sim-lmc: ftruncate");
        close(sfd);
        shm_unlink(shm_name);
        return 1;
    }

    SimDevDump req;
    memset(&req, 0, sizeof(req));
    req.surface_id = surface_id;
    strncpy(req.shm_name, shm_name, sizeof(req.shm_name) - 1);
    int ret = devctl(fd, DCMD_SIM_DUMP_SURFACE, &req, sizeof(req), NULL);
    if (ret != EOK || req.bytes == 0 || req.width == 0 || req.height == 0) {
        fprintf(stderr, "sim-lmc: dump surface %u failed (%s)\n", surface_id, strerror(ret));
        close(sfd);
        shm_unlink(shm_name);
        return 1;
    }

    uint8_t *px = (uint8_t *)mmap(NULL, req.bytes, PROT_READ, MAP_SHARED, sfd, 0);
    close(sfd);
    if (px == MAP_FAILED) {
        perror("sim-lmc: mmap");
        shm_unlink(shm_name);
        return 1;
    }

    FILE *fp = fopen(out_path, "wb");
    if (!fp) {
        perror("sim-lmc: fopen");
        munmap(px, req.bytes);
        shm_unlink(shm_name);
        return 1;
    }
    uint32_t row = req.width * 4u;
    uint32_t img_bytes = row * req.height;
    uint8_t hdr[54];
    memset(hdr, 0, sizeof(hdr));
    hdr[0] = 'B';
    hdr[1] = 'M';
    write_le32(hdr + 2, 54u + img_bytes);
    write_le32(hdr + 10, 54u);
    write_le32(hdr + 14, 40u);
    write_le32(hdr + 18, req.width);
    write_le32(hdr + 22, req.height); /* positive = bottom-up */
    write_le16(hdr + 26, 1u);
    write_le16(hdr + 28, 32u);
    write_le32(hdr + 34, img_bytes);

    int ok = (fwrite(hdr, 1, sizeof(hdr), fp) == sizeof(hdr));
    for (uint32_t y = 0; ok && y < req.height; ++y) {
        const uint8_t *sr = px + (size_t)(req.height - 1u - y) * req.stride;
        ok = (fwrite(sr, 1, row, fp) == row);
    }
    fclose(fp);
    munmap(px, req.bytes);
    shm_unlink(shm_name);
    return ok ? 0 : 1;
}

int main(int argc, char **argv)
{
    int fd = open(SIM_GPU_DEV_PATH, O_RDWR);
    if (fd < 0) {
        fprintf(stderr, "sim-lmc: cannot open %s: %s\n", SIM_GPU_DEV_PATH, strerror(errno));
        return 1;
    }

    int rc = 1;
    if (argc == 4 && strcmp(argv[1], "get") == 0 && strcmp(argv[2], "screen") == 0) {
        SimDevInfo info;
        memset(&info, 0, sizeof(info));
        int ret = devctl(fd, DCMD_SIM_GET_INFO, &info, sizeof(info), NULL);
        if (ret == EOK) {
            printf("screen 0 (0x0)\n"
                   "---------------------------------------\n"
                   "    - resolution:           x=%u, y=%u\n",
                   info.panel_w, info.panel_h);
            rc = 0;
        }
    } else if (argc == 4 && strcmp(argv[1], "get") == 0 && strcmp(argv[2], "layer") == 0) {
        SimDevLayerOrder lo;
        memset(&lo, 0, sizeof(lo));
        lo.layer_id = parse_u32(argv[3]);
        int ret = devctl(fd, DCMD_SIM_GET_LAYER, &lo, sizeof(lo), NULL);
        if (ret == EOK) {
            printf("layer %u (0x%x)\n    - surface render order:", lo.layer_id, lo.layer_id);
            for (uint32_t i = 0; i < lo.count; ++i) {
                printf(" %u(0x%x),", lo.ids[i], lo.ids[i]);
            }
            putchar('\n');
            rc = 0;
        }
    } else if (argc == 4 && strcmp(argv[1], "get") == 0 && strcmp(argv[2], "surface") == 0) {
        SimDevSurfaceState st;
        memset(&st, 0, sizeof(st));
        st.surface_id = parse_u32(argv[3]);
        int ret = devctl(fd, DCMD_SIM_GET_SURFACE, &st, sizeof(st), NULL);
        if (ret == EOK) {
            printf("surface %u:\n"
                   "    - visibility:           %u\n"
                   "    - native surface:       %u\n",
                   st.surface_id, st.visible, st.native_id);
            rc = 0;
        }
    } else if (argc == 7 && strcmp(argv[1], "set") == 0 && strcmp(argv[2], "layer") == 0 &&
               strcmp(argv[4], "render") == 0 && strcmp(argv[5], "order") == 0) {
        SimDevLayerOrder lo;
        memset(&lo, 0, sizeof(lo));
        lo.layer_id = parse_u32(argv[3]);
        char buf[256];
        strncpy(buf, argv[6], sizeof(buf) - 1);
        buf[sizeof(buf) - 1] = '\0';
        char *save = NULL;
        for (char *tok = strtok_r(buf, ",", &save); tok && lo.count < SIM_GPU_MAX_SURFACES;
             tok = strtok_r(NULL, ",", &save)) {
            if (*tok != '\0') {
                lo.ids[lo.count++] = parse_u32(tok);
            }
        }
        int ret = devctl(fd, DCMD_SIM_SET_LAYER, &lo, sizeof(lo), NULL);
        rc = (ret == EOK) ? 0 : 1;
    } else if (argc == 6 && strcmp(argv[1], "set") == 0 && strcmp(argv[2], "surface") == 0 &&
               strcmp(argv[4], "visibility") == 0) {
        SimDevSurfaceProp prop;
        memset(&prop, 0, sizeof(prop));
        prop.surface_id = parse_u32(argv[3]);
        prop.visible = parse_u32(argv[5]);
        int ret = devctl(fd, DCMD_SIM_SET_SURF_VIS, &prop, sizeof(prop), NULL);
        rc = (ret == EOK) ? 0 : 1;
    } else if (argc == 10 && strcmp(argv[1], "set") == 0 && strcmp(argv[2], "surface") == 0 &&
               (strcmp(argv[4], "source") == 0 || strcmp(argv[4], "destination") == 0) &&
               strcmp(argv[5], "region") == 0) {
        SimDevSurfaceProp prop;
        memset(&prop, 0, sizeof(prop));
        prop.surface_id = parse_u32(argv[3]);
        prop.x = atoi(argv[6]);
        prop.y = atoi(argv[7]);
        prop.w = atoi(argv[8]);
        prop.h = atoi(argv[9]);
        unsigned cmd = (argv[4][0] == 's') ? DCMD_SIM_SET_SURF_SRC : DCMD_SIM_SET_SURF_DST;
        int ret = devctl(fd, cmd, &prop, sizeof(prop), NULL);
        rc = (ret == EOK) ? 0 : 1;
    } else if (argc == 6 && strcmp(argv[1], "dump") == 0 && strcmp(argv[2], "surface") == 0 &&
               strcmp(argv[4], "to") == 0) {
        rc = cmd_dump_surface(fd, parse_u32(argv[3]), argv[5]);
    } else {
        fprintf(stderr, "sim-lmc: unsupported command\n");
        rc = 1;
    }

    close(fd);
    return rc;
}
