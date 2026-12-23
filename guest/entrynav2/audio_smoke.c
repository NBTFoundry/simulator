/* SPDX-License-Identifier: MPL-2.0 */
/* A tone as the unit's programs play one: `audio-smoke [ALSA name] [ms]`, through its libasound. */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#define RATE 44100
#define FORMAT_S16_LE 2
#define ACCESS_RW_INTERLEAVED 3

typedef struct snd_pcm snd_pcm_t;
int snd_pcm_open(snd_pcm_t **pcm, const char *name, int stream, int mode);
int snd_pcm_set_params(snd_pcm_t *pcm, int format, int access, unsigned channels, unsigned rate, int resample, unsigned us);
long snd_pcm_writei(snd_pcm_t *pcm, const void *data, unsigned long frames);
int snd_pcm_recover(snd_pcm_t *pcm, int err, int silent);
int snd_pcm_drain(snd_pcm_t *pcm);
int snd_pcm_close(snd_pcm_t *pcm);
const char *snd_strerror(int err);

int main(int argc, char **argv)
{
    const char *name = argc > 1 ? argv[1] : "entertainment";
    long total = (argc > 2 ? atol(argv[2]) : 1000) * RATE / 1000, played = 0;
    static int16_t data[441][2];
    snd_pcm_t *pcm;
    int err;

    if ((err = snd_pcm_open(&pcm, name, 0, 0)) < 0
        || (err = snd_pcm_set_params(pcm, FORMAT_S16_LE, ACCESS_RW_INTERLEAVED, 2, RATE, 1, 100000)) < 0) {
        fprintf(stderr, "audio-smoke: %s: %s\n", name, snd_strerror(err));
        return 1;
    }
    while (played < total) {
        for (int i = 0; i < 441; ++i) { /* 10 ms: 4 full turns of 400 Hz */
            data[i][0] = data[i][1] = (int16_t)(8000 * sinf(2 * (float)M_PI * 400 * (float)i / RATE));
        }
        long n = snd_pcm_writei(pcm, data, 441);
        if (n < 0 && snd_pcm_recover(pcm, (int)n, 1) < 0) {
            fprintf(stderr, "audio-smoke: %s: %s\n", name, snd_strerror((int)n));
            return 1;
        }
        played += n > 0 ? n : 0;
    }
    snd_pcm_drain(pcm);
    snd_pcm_close(pcm);
    printf("audio-smoke: %s played %ld frames\n", name, played);
    return 0;
}
