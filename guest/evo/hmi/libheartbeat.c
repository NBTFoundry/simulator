// SPDX-License-Identifier: MPL-2.0
/* libheartbeat.so.3 stand-in: the unit's process supervision. iDrive creates a probe
 * and beats it; nobody watches here. The real signatures are not known: the arguments
 * are ignored, the probe is a token that is never NULL. */
static int g_probe;

void *bio_probe_create(void)
{
    return &g_probe;
}

int bio_probe_beat(void)
{
    return 0;
}
