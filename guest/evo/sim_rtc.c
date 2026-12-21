// SPDX-License-Identifier: MPL-2.0
/*
 * sim-rtc: sets the clock of the emulated NBT Evo from QEMU's real-time clock.
 *
 * QNX starts at 1970 on QEMU's "virt" machine: nothing reads its PL031 RTC. The
 * simulator starts QEMU with the host's local time in that RTC (-rtc base=localtime),
 * and the guest has no time zone, so its time of day is the host's: iDrive's clock and
 * the logs read as on the host.
 *
 *   sim-rtc            sets the clock, prints the time
 */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <sys/mman.h>
#include <sys/neutrino.h>

#define PL031_BASE 0x09010000u /* QEMU virt: VIRT_RTC */
#define PL031_DR   0x000u      /* data register: seconds */

int main(void) {
    volatile uint32_t *rtc;
    struct timespec ts;
    char text[64];
    time_t now;

    if (ThreadCtl(_NTO_TCTL_IO, 0) == -1) { perror("sim-rtc: ThreadCtl"); return 1; }
    rtc = mmap_device_memory(NULL, 0x1000, PROT_READ | PROT_NOCACHE, 0, PL031_BASE);
    if (rtc == MAP_FAILED) { perror("sim-rtc: mmap_device_memory"); return 1; }
    now = (time_t)rtc[PL031_DR / 4];
    munmap_device_memory((void *)rtc, 0x1000);
    if (now < 1600000000) { fprintf(stderr, "sim-rtc: no time in the RTC (%ld)\n", (long)now); return 1; }
    memset(&ts, 0, sizeof ts);
    ts.tv_sec = now;
    if (clock_settime(CLOCK_REALTIME, &ts) == -1) { perror("sim-rtc: clock_settime"); return 1; }
    strftime(text, sizeof text, "%Y-%m-%d %H:%M:%S", gmtime(&now));
    printf("%s\n", text);
    return 0;
}
