/* SPDX-License-Identifier: MPL-2.0 */
/*
 * The EntryNav2's sound (`sim-sound`). The unit's programs play to its amplifier through
 * ALSA card 0: 8 channels of 32 bits at 44100 Hz (/etc/asound.conf, "dirana"), the first
 * two the music's, one each for guidance, telephone and the rest. Here card 0 is the
 * kernel's loopback; this program records its other end, mixes the channels to two and
 * hands them to the PC (common/sim_audio_proto.h). Silence is not handed on.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include <sound/asound.h>

#include "sim_audio_proto.h"
#include "window.h"

#define DEVICE "/dev/snd/pcmC0D1c"
#define CHANNELS 8
#define PERIOD 512
#define PERIODS 16

static struct snd_interval *interval(struct snd_pcm_hw_params *p, int which)
{
    return &p->intervals[which - SNDRV_PCM_HW_PARAM_FIRST_INTERVAL];
}

static void set_mask(struct snd_pcm_hw_params *p, int which, unsigned value)
{
    struct snd_mask *m = &p->masks[which - SNDRV_PCM_HW_PARAM_FIRST_MASK];
    memset(m, 0, sizeof(*m));
    m->bits[value / 32] = 1u << (value % 32);
}

static void set_value(struct snd_pcm_hw_params *p, int which, unsigned value)
{
    *interval(p, which) = (struct snd_interval){.min = value, .max = value, .integer = 1};
}

static int open_card(void)
{
    struct snd_pcm_hw_params hw;
    struct snd_pcm_sw_params sw;
    int fd = open(DEVICE, O_RDONLY | O_CLOEXEC);

    if (fd < 0) {
        return -1;
    }
    memset(&hw, 0, sizeof(hw));
    memset(hw.masks, 0xff, sizeof(hw.masks));
    for (int i = SNDRV_PCM_HW_PARAM_FIRST_INTERVAL; i <= SNDRV_PCM_HW_PARAM_LAST_INTERVAL; ++i) {
        interval(&hw, i)->max = ~0u;
    }
    hw.rmask = ~0u;
    hw.info = ~0u;
    set_mask(&hw, SNDRV_PCM_HW_PARAM_ACCESS, SNDRV_PCM_ACCESS_RW_INTERLEAVED);
    set_mask(&hw, SNDRV_PCM_HW_PARAM_FORMAT, SNDRV_PCM_FORMAT_S32_LE);
    set_value(&hw, SNDRV_PCM_HW_PARAM_CHANNELS, CHANNELS);
    set_value(&hw, SNDRV_PCM_HW_PARAM_RATE, SIM_AUDIO_RATE);
    set_value(&hw, SNDRV_PCM_HW_PARAM_PERIOD_SIZE, PERIOD);
    set_value(&hw, SNDRV_PCM_HW_PARAM_PERIODS, PERIODS);
    memset(&sw, 0, sizeof(sw));
    sw.period_step = 1;
    sw.avail_min = PERIOD;
    sw.start_threshold = 1;
    sw.stop_threshold = PERIOD * PERIODS;
    if (ioctl(fd, SNDRV_PCM_IOCTL_HW_PARAMS, &hw) != 0 || ioctl(fd, SNDRV_PCM_IOCTL_SW_PARAMS, &sw) != 0
        || ioctl(fd, SNDRV_PCM_IOCTL_PREPARE) != 0) {
        int err = errno;
        close(fd);
        errno = err;
        return -1;
    }
    return fd;
}

static int16_t clip(int32_t v)
{
    return (int16_t)(v > 32767 ? 32767 : v < -32768 ? -32768 : v);
}

int main(void)
{
    static int32_t in[PERIOD][CHANNELS];
    uint8_t *window = window_map("sim-sound");
    SimAudioRing *ring = window ? (SimAudioRing *)(void *)(window + SIM_AUDIO_OFF) : NULL;
    int fd;

    if (!ring) {
        return 1;
    }
    ring->version = SIM_AUDIO_VERSION;
    ring->rate = SIM_AUDIO_RATE;
    ring->channels = SIM_AUDIO_CHANNELS;
    ring->frames = SIM_AUDIO_FRAMES;
    ring->inputs = 0;
    ring->write_frames = 0;
    __sync_synchronize();
    ring->magic = SIM_AUDIO_MAGIC;
    if ((fd = open_card()) < 0) {
        fprintf(stderr, "sim-sound: " DEVICE ": %s\n", strerror(errno));
        return 1;
    }
    for (;;) {
        struct snd_xferi x = {.buf = in, .frames = PERIOD};
        uint32_t w = ring->write_frames;
        int32_t heard = 0;

        if (ioctl(fd, SNDRV_PCM_IOCTL_READI_FRAMES, &x) != 0) {
            if (errno != EPIPE && errno != EINTR) {
                fprintf(stderr, "sim-sound: " DEVICE ": %s\n", strerror(errno));
                return 1;
            }
            (void)ioctl(fd, SNDRV_PCM_IOCTL_PREPARE); /* it ran over: go on from now */
            continue;
        }
        for (snd_pcm_sframes_t i = 0; i < x.result; ++i) {
            int16_t *to = &ring->data[((w + (uint32_t)i) % SIM_AUDIO_FRAMES) * SIM_AUDIO_CHANNELS];
            int32_t both = 0;
            for (int c = 2; c < CHANNELS; ++c) {
                both += in[i][c] >> 16;
            }
            to[0] = clip((in[i][0] >> 16) + both);
            to[1] = clip((in[i][1] >> 16) + both);
            heard |= to[0] | to[1];
        }
        ring->inputs = heard != 0;
        if (heard) {
            __sync_synchronize();
            ring->write_frames = w + (uint32_t)x.result;
        }
    }
}
