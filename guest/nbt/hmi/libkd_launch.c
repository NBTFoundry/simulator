/* SPDX-License-Identifier: MPL-2.0 */
/* libKD.so for the unit's iDrive (HmiMain3D) alone: its main() hands the program to
 * NVIDIA's OpenKODE start, which runs kdMain. Windows come from libwal_nvidia.so. */
typedef int (*KdMainFn)(int argc, const char *const *argv);

int NvKdLaunch(KdMainFn entry, int argc, const char *const *argv);
int NvKdLaunch(KdMainFn entry, int argc, const char *const *argv)
{
    return entry(argc, argv);
}
