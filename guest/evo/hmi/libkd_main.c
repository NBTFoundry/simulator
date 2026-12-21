// SPDX-License-Identifier: MPL-2.0
/* libKD.so.1 on NBT Evo: OpenKODE Core's entry point. The unit's iDrive (HmiMain3D)
 * has no main(): the KD library owns it and calls the application's kdMain(), as the
 * OpenKODE specification describes. Nothing else of KD is imported by iDrive or its
 * libraries; the firmware's wrapper (libKD_X) also asks for kdGetError(). */
extern int kdMain(int argc, const char *const *argv);

int kdGetError(void)
{
    return 0; /* KD_SUCCESS */
}

int main(int argc, char **argv)
{
    return kdMain(argc, (const char *const *)argv);
}
