# SPDX-License-Identifier: MPL-2.0
"""Pure host unit tests for NBTFoundry multi-target simulator."""
from __future__ import annotations

import os
import struct
import sys
import tarfile
import tempfile
import unittest
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))

from nbtsim.cli import build_parser  # noqa: E402
from nbtsim.gpu import DEFAULT_GPU_BIN, GpuDaemon  # noqa: E402
from nbtsim.qcow2 import build_opt_tar  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402
from nbtsim.uboot import IH_MAGIC, build_boot_scr_uimg, build_uboot_env_sector  # noqa: E402


class TestTargets(unittest.TestCase):
    def test_evo_and_nbt_specs(self) -> None:
        evo = get_target("evo")
        nbt = get_target("nbt")
        self.assertEqual(evo.platform, "qnx6.5-armv7le")
        self.assertEqual(evo.hmi_root, "/opt/hmi/ID5/data/ro")
        self.assertEqual(evo.hmi_partition, "/net/hu-omap/fs/sda0")
        self.assertTrue(evo.ro_opt_partition)
        self.assertTrue(evo.capture_shim)
        self.assertTrue(evo.uses_uboot)

        self.assertEqual(nbt.platform, "qnx6.5-x86")
        self.assertEqual(nbt.hmi_root, "/var/opt/hmi/data/rw")
        self.assertIsNone(nbt.hmi_partition)
        self.assertFalse(nbt.ro_opt_partition)
        self.assertFalse(nbt.capture_shim)
        self.assertFalse(nbt.uses_uboot)

    def test_unknown_target_raises(self) -> None:
        with self.assertRaises(ValueError):
            get_target("cic")


class TestUBoot(unittest.TestCase):
    def test_boot_scr_uimg_crcs(self) -> None:
        img = build_boot_scr_uimg("echo hi\n", name="test")
        self.assertGreater(len(img), 64 + 8)
        magic, hcrc, _t, size, _load, _ep, dcrc, os_id, arch, itype, comp, name = struct.unpack(
            ">IIIIIII4B32s", img[:64]
        )
        self.assertEqual(magic, IH_MAGIC)
        self.assertEqual(os_id, 5)
        self.assertEqual(arch, 2)
        self.assertEqual(itype, 6)
        self.assertEqual(comp, 0)
        self.assertEqual(name.rstrip(b"\x00"), b"test")
        payload = img[64:]
        self.assertEqual(len(payload), size)
        self.assertEqual(dcrc, zlib.crc32(payload) & 0xFFFFFFFF)
        hdr_zeroed = img[:4] + b"\x00\x00\x00\x00" + img[8:64]
        self.assertEqual(hcrc, zlib.crc32(hdr_zeroed) & 0xFFFFFFFF)

    def test_env_sector_crc(self) -> None:
        sec = build_uboot_env_sector("echo ok", bootdelay=0)
        self.assertEqual(len(sec), 0x40000)
        crc = struct.unpack("<I", sec[:4])[0]
        self.assertEqual(crc, zlib.crc32(sec[4:]) & 0xFFFFFFFF)
        self.assertTrue(sec[4:].startswith(b"bootdelay=0\x00bootcmd=echo ok\x00\x00"))


class TestQcow2OptTar(unittest.TestCase):
    def test_build_opt_tar_prunes_normalizes_and_adds_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "sys", "etc"))
            os.makedirs(os.path.join(td, "sys", "bin"))
            os.makedirs(os.path.join(td, "nav", "eceusa"))
            cfg = os.path.join(td, "sys", "etc", "starter.cfg")
            with open(cfg, "w", encoding="utf-8") as f:
                f.write("<DynamicConfig/>")
            bin_path = os.path.join(td, "sys", "bin", "starter")
            with open(bin_path, "wb") as f:
                f.write(b"\x7fELF")
            os.chmod(bin_path, 0o755)
            with open(os.path.join(td, "nav", "eceusa", "big.bin"), "wb") as f:
                f.write(b"x")

            out_tar = os.path.join(td, "opt.tar")
            total = build_opt_tar(td, out_tar, skip_prefixes=("nav/",))
            self.assertEqual(total % (1024 * 1024), 0)

            with tarfile.open(out_tar, "r") as tf:
                members = {m.name: m for m in tf.getmembers()}
                self.assertIn("opt/sys/etc/starter.cfg", members)
                self.assertEqual(members["opt/sys/etc/starter.cfg"].uid, 0)
                self.assertEqual(members["opt/sys/etc/starter.cfg"].gid, 0)
                self.assertEqual(members["opt/sys/etc/starter.cfg"].mode, 0o644)
                self.assertEqual(members["opt/sys/bin/starter"].mode, 0o755)
                self.assertIn("opt/hmi/ID5/data/ro/Plugins", members)
                self.assertNotIn("opt/nav/eceusa/big.bin", members)
                self.assertTrue(members["opt/hmi/bin"].issym())
                self.assertEqual(members["opt/hmi/bin"].linkname, "ID5/bin")
                self.assertEqual(members["opt/hmi/data"].linkname, "ID5/data")
                self.assertEqual(members["opt/hmi/lib"].linkname, "ID5/lib")


class TestGpuAndCli(unittest.TestCase):
    def test_cli_screenshot_and_gpu_flags(self) -> None:
        parser = build_parser()
        args_up = parser.parse_args(["up", "--target", "evo", "--no-gpu", "--headless"])
        self.assertTrue(args_up.no_gpu)
        self.assertTrue(args_up.headless)
        args_sc = parser.parse_args(["screenshot", "--profile", "p1", "/tmp/shot.png"])
        self.assertEqual(args_sc.profile, "p1")
        self.assertEqual(args_sc.output, "/tmp/shot.png")

    def test_gpu_daemon_headless_ipc(self) -> None:
        if not os.path.exists(DEFAULT_GPU_BIN):
            self.skipTest("build/host/nbt-sim-gpu not built")
        with tempfile.TemporaryDirectory() as td:
            shm = os.path.join(td, "ivshmem.bin")
            sock = os.path.join(td, "gpu.sock")
            log = os.path.join(td, "gpu.log")
            png = os.path.join(td, "shot.png")
            daemon = GpuDaemon(shm_path=shm, ctrl_sock=sock, log_path=log, headless=True)
            try:
                st = daemon.start()
                self.assertTrue(st["ok"])
                self.assertTrue(st["host_ready"])
                self.assertEqual(st["panel_w"], 1440)
                self.assertEqual(st["panel_h"], 540)
                shot = daemon.screenshot(png)
                self.assertTrue(shot["ok"])
                self.assertTrue(os.path.exists(png))
                with open(png, "rb") as f:
                    self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
            finally:
                daemon.stop()
            self.assertFalse(os.path.exists(sock))


if __name__ == "__main__":
    unittest.main()
