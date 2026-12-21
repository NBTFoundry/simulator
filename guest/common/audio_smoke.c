/* SPDX-License-Identifier: MPL-2.0 */
/*
 * audio-smoke [seconds] [hz]: plays a sine (default 1 s, 1000 Hz, 44100 Hz stereo) the way
 * an application does on the unit: QNX's PCM API from the unit's own libasound
 * (NBT Evo: /opt/mm/lib/libasound, so through dev-libasound and A2I into sim-ioamp, then
 * the host), else libasound.so.2 (the original NBT: io-audio).
 * Prints "AUDIO_SMOKE: PASS <frames>" once everything was written and played out.
 */
#include <dlfcn.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/asoundlib.h>

typedef int (*OpenFn)(snd_pcm_t **, int *, int *, int);
typedef int (*ParamsFn)(snd_pcm_t *, snd_pcm_channel_params_t *);
typedef int (*PrepareFn)(snd_pcm_t *, int);
typedef ssize_t (*WriteFn)(snd_pcm_t *, const void *, size_t);
typedef int (*FlushFn)(snd_pcm_t *, int);
typedef int (*CloseFn)(snd_pcm_t *);

int main(int argc, char **argv) {
    double seconds = argc > 1 ? atof(argv[1]) : 1.0;
    double hz = argc > 2 ? atof(argv[2]) : 1000.0;
    const int rate = 44100, frag = 4096;
    void *lib = dlopen("/opt/mm/lib/libasound/libasound.so", RTLD_NOW);
    if (!lib) lib = dlopen("libasound.so.2", RTLD_NOW);
    if (!lib) { printf("AUDIO_SMOKE: FAIL no libasound (%s)\n", dlerror()); return 1; }
    OpenFn open_preferred = (OpenFn)dlsym(lib, "snd_pcm_open_preferred");
    ParamsFn params_fn = (ParamsFn)dlsym(lib, "snd_pcm_plugin_params");
    PrepareFn prepare = (PrepareFn)dlsym(lib, "snd_pcm_plugin_prepare");
    WriteFn write_fn = (WriteFn)dlsym(lib, "snd_pcm_plugin_write");
    FlushFn flush = (FlushFn)dlsym(lib, "snd_pcm_plugin_flush");
    CloseFn close_fn = (CloseFn)dlsym(lib, "snd_pcm_close");
    if (!open_preferred || !params_fn || !prepare || !write_fn || !flush || !close_fn) {
        printf("AUDIO_SMOKE: FAIL libasound lacks the PCM plugin API\n");
        return 1;
    }
    snd_pcm_t *pcm = NULL;
    int card = 0, dev = 0, rc;
    if ((rc = open_preferred(&pcm, &card, &dev, SND_PCM_OPEN_PLAYBACK)) < 0 || !pcm) {
        printf("AUDIO_SMOKE: FAIL open %d\n", rc);
        return 1;
    }
    snd_pcm_channel_params_t p;
    memset(&p, 0, sizeof p);
    p.channel = SND_PCM_CHANNEL_PLAYBACK;
    p.mode = SND_PCM_MODE_BLOCK;
    p.start_mode = SND_PCM_START_FULL;
    p.stop_mode = SND_PCM_STOP_STOP;
    p.buf.block.frag_size = frag;
    p.buf.block.frags_min = 1;
    p.buf.block.frags_max = 4;
    p.format.interleave = 1;
    p.format.format = SND_PCM_SFMT_S16_LE;
    p.format.rate = rate;
    p.format.voices = 2;
    if ((rc = params_fn(pcm, &p)) < 0 || (rc = prepare(pcm, SND_PCM_CHANNEL_PLAYBACK)) < 0) {
        printf("AUDIO_SMOKE: FAIL params %d (why %u)\n", rc, p.why_failed);
        close_fn(pcm);
        return 1;
    }
    long total = (long)(seconds * rate), done = 0;
    int16_t buf[4096 / 2];
    double phase = 0, step = 2 * M_PI * hz / rate;
    while (done < total) {
        int n = frag / 4;
        for (int i = 0; i < n; i++) {
            int16_t v = done + i < total ? (int16_t)(8000 * sin(phase)) : 0;
            phase += step;
            buf[2 * i] = buf[2 * i + 1] = v;
        }
        ssize_t w = write_fn(pcm, buf, (size_t)frag);
        if (w != frag) { printf("AUDIO_SMOKE: FAIL write %ld at %ld\n", (long)w, done); close_fn(pcm); return 1; }
        done += n;
    }
    flush(pcm, SND_PCM_CHANNEL_PLAYBACK);
    close_fn(pcm);
    printf("AUDIO_SMOKE: PASS %ld frames, %.0f Hz, card %d device %d\n", done, hz, card, dev);
    return 0;
}
