# SPDX-License-Identifier: MPL-2.0
"""Pure host unit tests for NBTFoundry multi-target simulator."""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import http.client
import io
import mmap
import os
import re
import shlex
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import zlib
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))

from nbtsim import cli  # noqa: E402
from nbtsim.cli import build_parser  # noqa: E402
from nbtsim.gpu import DEFAULT_GPU_BIN, GpuDaemon, gpu_rpc  # noqa: E402
from nbtsim import catalog, languages, multiboot, nbt_firmware, paths, setup_cmd, update, use  # noqa: E402
from nbtsim.qcow2 import boot_args, build_opt_tar, machine_args  # noqa: E402
from nbtsim.qemu import build_qemu_cmd  # noqa: E402
from nbtsim.targets import get_target  # noqa: E402
from nbtsim.uboot import IH_MAGIC, build_boot_scr_uimg, build_uboot_env_sector  # noqa: E402


class TestCatalog(unittest.TestCase):
    def test_platform_packages_keep_their_contents_when_the_names_match(self) -> None:
        name = "gauges-1.0.0.nbt"
        arm, linux = b"evo package", b"entrynav2 package"
        responses = [io.BytesIO(arm), io.BytesIO(linux)]
        with (
            tempfile.TemporaryDirectory() as cache,
            mock.patch.object(catalog, "APPS", cache),
            mock.patch.object(catalog.urllib.request, "urlopen", side_effect=responses) as fetch,
        ):
            arm_file = {"name": name, "url": "https://example.test/arm",
                        "sha256": hashlib.sha256(arm).hexdigest()}
            linux_file = {"name": name, "url": "https://example.test/linux",
                          "sha256": hashlib.sha256(linux).hexdigest()}
            arm_path = catalog._fetch(arm_file)
            linux_path = catalog._fetch(linux_file)
            with open(arm_path, "rb") as fh:
                self.assertEqual(fh.read(), arm)
            with open(linux_path, "rb") as fh:
                self.assertEqual(fh.read(), linux)
            self.assertEqual(os.path.basename(arm_path), name)
            self.assertEqual(os.path.basename(linux_path), name)
            self.assertEqual(catalog._fetch(arm_file), arm_path)
            self.assertEqual(fetch.call_count, 2)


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

    def test_what_differs_between_the_targets(self) -> None:
        evo = get_target("evo")
        nbt = get_target("nbt")
        self.assertEqual(evo.panel, (1440, 540))
        self.assertEqual(nbt.panel, (1280, 480))
        self.assertTrue(evo.opt_required)
        self.assertFalse(nbt.opt_required)  # boots on a skeleton /opt: no dump kept for it
        self.assertEqual(nbt.hmi_ro, "/opt/hmi/data/ro")  # the installer's `direct` probe
        self.assertTrue(nbt.firmware_version.startswith("NBT_"))
        self.assertIn("pci-virt", evo.target_bins)
        self.assertIn("kd/libKD.so", nbt.target_bins)
        self.assertNotEqual(evo.default_ssh_port, nbt.default_ssh_port)

    def test_qemu_arguments(self) -> None:
        evo = get_target("evo")
        nbt = get_target("nbt")
        self.assertNotIn("kvm", machine_args(evo))
        self.assertEqual(machine_args(evo)[machine_args(evo).index("-rtc") + 1], "base=localtime")  # sim-rtc
        args = machine_args(nbt)
        self.assertEqual(args[:3], [nbt.qemu_bin, "-M", "pc"])
        self.assertEqual(args[args.index("-cpu") + 1], "n270,-ss")
        self.assertEqual(args[-args[::-1].index("-accel")], "tcg")  # the last one: the fallback
        boot = boot_args(nbt, "/q", "/unused", "/fat", "/fat/ifs.bin")
        self.assertEqual(boot[boot.index("-kernel") + 1], "/fat/ifs.bin")
        self.assertNotIn("-bios", boot)
        self.assertIn("-bios", boot_args(evo, "/q", "/env", "/fat", "/fat/ifs.bin"))

    def test_phone_wifi_card(self) -> None:
        for name in ("evo", "nbt"):
            target = get_target(name)
            self.assertEqual(target.phone_ip, "172.16.222.1")
            with tempfile.TemporaryDirectory() as tmp:
                os.makedirs(os.path.join(tmp, "fat"))
                open(os.path.join(tmp, "fat", "ifs.bin"), "wb").close()
                cmd = " ".join(build_qemu_cmd(target, tmp, os.path.join(tmp, "run"), "/u-boot.bin", 2222,
                                              "/o.qcow2", phone_port=8223))
            self.assertIn(f"e1000,netdev=wifi,addr={target.pci_addrs['wifi']}", cmd)
            self.assertIn("restrict=on,hostfwd=tcp:127.0.0.1:8223-172.16.222.1:8080,hostfwd=tcp:127.0.0.1:9223-172.16.222.1:8081", cmd)
        # NBT EVO's pci-virt: INTx (slot + pin - 1) % 4; the phone's card shares no line
        slots = get_target("evo").pci_addrs
        lines = {(int(slots["usb_ehci"], 16) + 3) % 4, int(slots["e1000"], 16) % 4}
        self.assertNotIn(int(slots["wifi"], 16) % 4, lines)


class TestMultiboot(unittest.TestCase):
    def test_header_in_front_of_the_image(self) -> None:
        ifs = bytearray(64)
        struct.pack_into("<I", ifs, 12, 0x401234)  # startup_vaddr
        struct.pack_into("<I", ifs, 20, 0x400000)  # image_paddr
        out = multiboot.wrap(bytes(ifs))
        magic, flags, checksum, header, load, load_end, bss_end, entry = struct.unpack_from("<8I", out)
        self.assertEqual(magic, 0x1BADB002)
        self.assertEqual((magic + flags + checksum) & 0xFFFFFFFF, 0)
        self.assertTrue(flags & 0x10000)
        self.assertEqual(header, load)
        self.assertEqual(load + multiboot.HEADER_SIZE, 0x400000)  # the image lands at its address
        self.assertEqual((load_end, bss_end, entry), (0, 0, 0x401234))
        self.assertEqual(out[multiboot.HEADER_SIZE:], bytes(ifs))

    def test_refuses_what_is_not_a_boot_image(self) -> None:
        with self.assertRaises(ValueError):
            multiboot.wrap(b"short")
        with self.assertRaises(ValueError):
            multiboot.wrap(bytes(64))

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
    def test_process_times(self) -> None:
        from nbtsim.fill import cpu_times

        listing = ("     pid name                   sid  start time   utime  stime cutime cstime\n"
                   "       1 c/boot/procnto-smp       1 Jan 01  1970  6m04s  3.548  0.001  0.000\n"
                   "12111899 anager/slots/0/gui 1155094 Dec 22 12:39  6.545  1.659  0.590  0.088\n")
        self.assertEqual({k: round(v, 3) for k, v in cpu_times(listing).items()},
                         {("1", "procnto-smp"): 367.548, ("12111899", "gui"): 8.204})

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


    def test_skeleton_opt_without_a_dump(self) -> None:
        nbt = get_target("nbt")
        with tempfile.TemporaryDirectory() as td:
            out_tar = os.path.join(td, "opt.tar")
            build_opt_tar(None, out_tar, layout_dirs=nbt.opt_layout_dirs, layout_links=nbt.opt_layout_links,
                          minimal_prefixes=nbt.opt_minimal_prefixes, firmware_version=nbt.firmware_version)
            with tarfile.open(out_tar, "r") as tf:
                members = {m.name: m for m in tf.getmembers()}
                self.assertTrue(members["opt/hmi/data/ro/Plugins"].isdir())
                self.assertTrue(members["opt/sys/bin"].isdir())
                self.assertNotIn("opt/hmi/bin", members)  # Evo's links
                version = tf.extractfile(members["opt/sys/etc/nbt_version.txt"]).read().decode()
                self.assertTrue(version.startswith("NBT_"))


    def test_units_etc_without_accounts_and_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            etc = os.path.join(td, "etc")
            os.makedirs(os.path.join(etc, "someip"))
            os.makedirs(os.path.join(etc, "ssh"))
            for rel, text in (("someip/someip.conf", "65535 65535\n"), ("ssh/ssh_host_rsa_key", "secret"),
                              ("shadow", "root:x"), ("passwd", "root"), ("servicebroker.cfg", "cfg")):
                with open(os.path.join(etc, rel), "w", encoding="utf-8") as f:
                    f.write(text)
            out_tar = os.path.join(td, "opt.tar")
            build_opt_tar(None, out_tar, layout_dirs=(), layout_links=(), etc_src_dir=etc)
            with tarfile.open(out_tar, "r") as tf:
                names = set(tf.getnames())
            self.assertIn("unit-etc/someip/someip.conf", names)
            self.assertIn("unit-etc/servicebroker.cfg", names)
            self.assertFalse({n for n in names if "ssh" in n or "shadow" in n or "passwd" in n})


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
                gl = os.path.join(td, "snapshot.gl")
                if gpu_rpc(sock, {"cmd": "gl_save", "path": gl}).get("ok"):  # else no OpenGL ES 3.1 here
                    self.assertEqual(gpu_rpc(sock, {"cmd": "gl_load", "path": gl}), {"ok": True})
                    self.assertTrue(daemon.screenshot(png)["ok"])
                self.assertFalse(gpu_rpc(sock, {"cmd": "gl_load", "path": png})["ok"])  # not such a file
            finally:
                daemon.stop()
            self.assertFalse(os.path.exists(sock))

    def test_snapshot_of_another_image(self) -> None:
        from nbtsim.snapshot import Snapshots

        with tempfile.TemporaryDirectory() as cache:
            folder = os.path.join(cache, "runs", "p")
            os.makedirs(folder)
            open(os.path.join(cache, "base.qcow2"), "wb").close()
            snapshots = Snapshots(os.path.join(folder, "none.sock"), None, folder)
            with open(os.path.join(folder, "snapshot-a.gl.disks"), "w", encoding="utf-8") as fh:
                fh.write('{"base.qcow2": 1}')
            with self.assertRaisesRegex(RuntimeError, "made anew"):
                snapshots.load("a")
            with self.assertRaisesRegex(RuntimeError, "letters"):
                snapshots.load("../a")
            snapshots.forget()
            self.assertEqual(os.listdir(folder), [])

    def test_gpu_window_events(self) -> None:
        if not os.path.exists(DEFAULT_GPU_BIN):
            self.skipTest("build/host/nbt-sim-gpu not built")
        with tempfile.TemporaryDirectory() as td:
            daemon = GpuDaemon(shm_path=os.path.join(td, "ivshmem.bin"), ctrl_sock=os.path.join(td, "gpu.sock"),
                               log_path=os.path.join(td, "gpu.log"), headless=True, title="test")
            try:
                daemon.start()
                self.assertEqual(daemon.events(), [])
                daemon.input("turn 1")
                daemon.input("drop /tmp/a b\\c.nbtr")
                self.assertEqual(daemon.events(), ["turn 1", "drop /tmp/a b\\c.nbtr"])
                self.assertEqual(daemon.events(), [])
                daemon.set_title("NBT EVO simulator - ready")  # no window: accepted, nothing to do
            finally:
                daemon.stop()

    def test_gpu_programs_do_not_share_vertex_arrays(self) -> None:
        """An application leaves short arrays behind; iDrive's draws come after it, and use none."""
        if not os.path.exists(DEFAULT_GPU_BIN):
            self.skipTest("build/host/nbt-sim-gpu not built")
        with open(os.path.join(os.path.dirname(os.path.dirname(DEFAULT_GPU_BIN)), "gl-stream", "gl_commands.h"),
                  encoding="utf-8") as fh:
            ids = {name: int(value) for name, value in re.findall(r"NBTGL_ID_(\w+) = (\d+)", fh.read())}
        # common/sim_gpu_proto.h: SimGpuHeader.mailbox; the SDK's command buffer
        mailbox, commands = 0x1000 + 800, 0x1000000 + (6 << 20)
        create, run = 1, 3
        with tempfile.TemporaryDirectory() as td:
            shm = os.path.join(td, "ivshmem.bin")
            daemon = GpuDaemon(shm_path=shm, ctrl_sock=os.path.join(td, "gpu.sock"),
                               log_path=os.path.join(td, "gpu.log"), headless=True)
            try:
                daemon.start()
                with open(shm, "r+b") as fh, mmap.mmap(fh.fileno(), 0) as mem:
                    def send(op: int, *args: int) -> int:
                        seq = struct.unpack_from("<I", mem, mailbox + 4)[0] + 1
                        struct.pack_into("<5I", mem, mailbox + 8, op, *args, *[0] * (4 - len(args)))
                        struct.pack_into("<I", mem, mailbox, seq)
                        end = time.monotonic() + 10
                        while struct.unpack_from("<I", mem, mailbox + 4)[0] != seq:
                            self.assertLess(time.monotonic(), end, "no answer")
                            time.sleep(0.001)
                        return struct.unpack_from("<i", mem, mailbox + 28)[0]

                    def batch(surface: int, *words: int) -> int:
                        struct.pack_into(f"<{len(words)}I", mem, commands, *words)
                        return send(run, surface, len(words) * 4)

                    draw = (ids["glDrawArrays"] << 16, 4, 0, 30)  # triangles from 30 vertices
                    enable = (ids["glEnableVertexAttribArray"] << 16, 0)
                    short = (0xFFF0 << 16, 0, 2, 0x1406, 0, 8, 0, 24, *[0] * 6)  # a client array, 3 vertices
                    self.assertEqual(send(create, 1291, 64, 64, 8), 0)
                    self.assertEqual(batch(1291, *enable, *short), 0)
                    self.assertNotEqual(batch(1291, *draw), 0)  # its own: more than it sent
                    self.assertEqual(send(create, 256, 64, 64, 8), 0)
                    self.assertEqual(batch(256, *draw), 0)
                self.assertEqual(daemon.status()["gl_refused"], 1)
            finally:
                daemon.stop()

    def test_gpu_shows_every_new_window(self) -> None:
        """The EntryNav2 gives every window a number of its own: the twentieth is on the screen as the first."""
        if not os.path.exists(DEFAULT_GPU_BIN):
            self.skipTest("build/host/nbt-sim-gpu not built")
        # common/sim_gpu_proto.h: SimGpuHeader, its layer, its surfaces, the first picture
        header, picture = 0x1000, 0x10000
        layer, surfaces = header + 64, header + 128
        with tempfile.TemporaryDirectory() as td:
            shm = os.path.join(td, "ivshmem.bin")
            daemon = GpuDaemon(shm_path=shm, ctrl_sock=os.path.join(td, "gpu.sock"),
                               log_path=os.path.join(td, "gpu.log"), headless=True)
            try:
                daemon.start()
                with open(shm, "r+b") as fh, mmap.mmap(fh.fileno(), 0) as mem:
                    struct.pack_into("<2I", mem, header, 0x53475055, 1)
                    for number in range(1000, 1020):
                        colour = (number % 200, 100, 50)
                        mem[picture:picture + 64 * 64 * 4] = bytes((*colour, 255)) * (64 * 64)
                        # shown, no alpha, in memory at place 0, 64 x 64 over the whole panel, its first frame
                        struct.pack_into("<9I8i4I", mem, surfaces, number, number, 1, 9, 1, 0, 64, 64, 256,
                                         0, 0, 64, 64, 0, 0, 1440, 540, 1, 0, 1, 0)
                        struct.pack_into("<3I", mem, layer, 0x80000000, 1, number)
                        shot = daemon.screenshot(os.path.join(td, "shot.png"))
                        self.assertEqual(tuple(sorted(shot["center"][:3])), tuple(sorted(colour)), f"window {number}")
            finally:
                daemon.stop()

    def test_gpu_audio_ring(self) -> None:
        """The guest's sound ring (common/sim_audio_proto.h) as sim-ioamp fills it, counted headless."""
        if not os.path.exists(DEFAULT_GPU_BIN):
            self.skipTest("build/host/nbt-sim-gpu not built")
        import mmap
        import struct
        ring_off, frames = 0x00F00000, 131072
        with tempfile.TemporaryDirectory() as td:
            shm = os.path.join(td, "ivshmem.bin")
            daemon = GpuDaemon(shm_path=shm, ctrl_sock=os.path.join(td, "gpu.sock"),
                               log_path=os.path.join(td, "gpu.log"), headless=True)
            try:
                daemon.start()
                self.assertFalse(daemon.audio()["ring"])
                with open(shm, "r+b") as f:
                    m = mmap.mmap(f.fileno(), 0)
                    m[ring_off:ring_off + 32] = struct.pack("<8I", 0x53415544, 1, 44100, 2, frames, 0, 0, 0)
                    time.sleep(0.2)  # the host takes the ring as it stands
                    m[ring_off + 64:ring_off + 64 + 4000] = struct.pack("<2000h", *([1000, -1000] * 1000))
                    m[ring_off + 20:ring_off + 24] = struct.pack("<I", 1000)
                    m[ring_off + 28:ring_off + 32] = struct.pack("<I", 1)
                    deadline = time.monotonic() + 5
                    st = daemon.audio()
                    while st["frames"] < 1000 and time.monotonic() < deadline:
                        time.sleep(0.05)
                        st = daemon.audio()
                    m.close()
                self.assertTrue(st["ring"])
                self.assertEqual((st["frames"], st["loud_frames"], st["device"]), (1000, 1000, ""))
            finally:
                daemon.stop()


class TestApp(unittest.TestCase):
    def test_parsers(self) -> None:
        args = build_parser().parse_args(["app", "--target", "nbt", "--release", "none", "--keep"])
        self.assertEqual((args.subcmd, args.target, args.release, args.keep), ("app", "nbt", "none", True))
        self.assertEqual(build_parser().parse_args(["install-desktop"]).subcmd, "install-desktop")

    def test_desktop_entries(self) -> None:
        from nbtsim.app import cmd_install_desktop
        with tempfile.TemporaryDirectory() as td:
            here = mock.patch.object(paths, "has_image", lambda unit: unit != "nbt")
            here.start()
            self.addCleanup(here.stop)
            old = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            try:
                self.assertEqual(cmd_install_desktop(build_parser().parse_args(["install-desktop"])), 0)
            finally:
                if old is None:
                    del os.environ["XDG_DATA_HOME"]
                else:
                    os.environ["XDG_DATA_HOME"] = old
            with open(os.path.join(td, "applications", "nbtfoundry-simulator-evo.desktop"), encoding="utf-8") as fh:
                evo = fh.read()
            self.assertIn("Name=NBT EVO simulator", evo)
            self.assertIn(os.path.join(ROOT, "bin", "nbt-sim") + " app --target evo --log ", evo)
            self.assertTrue(os.path.exists(os.path.join(td, "applications", "nbtfoundry-simulator-entrynav2.desktop")))
            # Not set up here: no entry that would only fail.
            self.assertFalse(os.path.exists(os.path.join(td, "applications", "nbtfoundry-simulator-nbt.desktop")))
            self.assertTrue(os.path.exists(os.path.join(td, "icons", "hicolor", "scalable", "apps",
                                                        "nbtfoundry-simulator.svg")))


class TestUse(unittest.TestCase):
    """The commands for a unit that runs."""

    def ctl(self, *words: str, unit: str = "nbt") -> tuple[list[str], float]:
        """What the unit's shell is given, and the seconds waited here."""
        given: list[str] = []
        waited: list[float] = []

        def shell(sup: object, command: str, **more: object) -> tuple[int, str, str]:
            given.append(command)
            return 0, "ok\n" * (command.count("&&") + 1), ""

        sup = mock.Mock(target=get_target(unit))
        with mock.patch.object(use, "attach", lambda args: sup), mock.patch.object(use, "ssh_rc", shell), \
                mock.patch.object(use.time, "sleep", waited.append):
            self.assertEqual(use.cmd_ctl(mock.Mock(words=list(words))), 0)
        return given, sum(waited)

    def test_steps_for_the_controller(self) -> None:
        ctl = f"{get_target('nbt').controller} ctl"
        self.assertEqual(self.ctl("turn", "-2", "push"), ([f"{ctl} turn -2 && {ctl} push"], 0))
        self.assertEqual(self.ctl("hold", "back", "1.5"), ([f"{ctl} key back down", f"{ctl} key back up"], 1.5))
        self.assertEqual(self.ctl("hold", "push", "1"), ([f"{ctl} push down", f"{ctl} push up"], 1.0))
        self.assertEqual(self.ctl("menu", "wait", "2", "tilt", "left"), ([f"{ctl} key menu", f"{ctl} tilt left"], 2.0))
        self.assertEqual(self.ctl("conn", "list"), ([f"{ctl} conn list"], 0))

    def test_what_the_car_does(self) -> None:
        ctl = f"{get_target('evo').controller} ctl"
        self.assertEqual(self.ctl("reverse", "on", "wait", "5", "reverse", "off"), ([f"{ctl} reverse on", f"{ctl} reverse off"], 5.0))
        self.assertEqual(self.ctl("rpm", "3000", "call", "ring", "Anna", "wait", "2", "push"),
                         ([f"{ctl} rpm 3000 && {ctl} call ring Anna", f"{ctl} push"], 2.0))
        self.assertEqual(self.ctl("call", "ring", "wait", "1", "call", "end"), ([f"{ctl} call ring", f"{ctl} call end"], 1.0))
        for words in (("push", "reverse"), ("push", "call", "me"), ("rpm", "fast"), ("push", "guidance", "loud")):
            with self.assertRaises(RuntimeError, msg=words):
                self.ctl(*words)

    def test_a_finger_on_the_touch_screen(self) -> None:
        ctl = f"{get_target('evo').controller} ctl"
        self.assertEqual(self.ctl("tap", "700", "270", unit="evo"), ([f"{ctl} touch down 700 270 && {ctl} touch up 700 270"], 0))
        steps = self.ctl("swipe", "100", "270", "900", "270", unit="evo")[0][0].split(" && ")
        self.assertEqual([steps[0], steps[1], steps[-2], steps[-1]],
                         [f"{ctl} touch {at} 270" for at in ("down 100", "move 200", "move 900", "up 900")])
        for unit, words in (("nbt", ("tap", "1", "2")), ("evo", ("tap", "1")), ("evo", ("swipe", "1", "2", "3"))):
            with self.assertRaises(RuntimeError, msg=words):
                self.ctl(*words, unit=unit)

    def test_what_is_no_step(self) -> None:
        for words in (("turn",), ("turn", "left"), ("push", "jump"), ("hold", "back"), ("tilt",)):
            with self.assertRaises(RuntimeError, msg=words):
                self.ctl(*words)

    def test_a_unit_that_does_not_run_is_said(self) -> None:
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stderr(io.StringIO()) as said:
            for command in (["status"], ["down"], ["open"], ["ctl", "push"], ["ssh", "true"], ["screenshot", "x.png"],
                            ["snapshot", "list"], ["install", "doom"], ["apps"], ["leave"], ["log", "manager"]):
                with self.assertRaises(SystemExit) as end:
                    cli.main([*command[:1], "--target", "nbt", "--cache-root", root, *command[1:]])
                self.assertIn("is not running. Start it: nbt-sim up", str(end.exception), command)
        self.assertEqual(said.getvalue(), "")


class TestReadme(unittest.TestCase):
    def test_its_commands_are_there(self) -> None:
        """Every ./bin/nbt-sim line and script in README is one the program knows."""
        parser, found = cli.build_parser(), 0
        for name in ("README.md", "docs/agents.md"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                lines = re.findall(r"^(?:\./bin/)?(nbt-sim|python3|\./setup\.sh) (.*)$", fh.read(), re.M)
            for program, rest in lines:
                words = shlex.split(rest, comments=True)
                if words and words[-1] == "&":
                    words.pop()
                with self.subTest(rest):
                    found += 1
                    if program == "python3":
                        self.assertTrue(os.path.isfile(os.path.join(ROOT, words[0])))
                    else:
                        parser.parse_args((["setup"] if "setup" in program else []) + words)
        self.assertGreater(found, 15)


class TestReadyStart(unittest.TestCase):
    """The window's fast start: when its snapshot is of use, and when the screen is up."""

    def setUp(self) -> None:
        from nbtsim import ready
        self.ready = ready
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.image, self.release = os.path.join(self.dir, "sim.img"), os.path.join(self.dir, "runs", "a.nbtr")
        os.makedirs(os.path.join(self.dir, "runs", "app"))
        for path in (self.image, self.release, os.path.join(self.dir, "window")):
            self.write(path, "1")
        window = mock.patch.object(ready, "DEFAULT_GPU_BIN", os.path.join(self.dir, "window"))
        window.start()
        self.addCleanup(window.stop)
        self.sup = mock.Mock(run_dir=os.path.join(self.dir, "runs", "app"), cache_dir=self.dir)
        self.sup.target.qemu_bin = "true"
        self.sup.command.return_value = ["qemu", "-m", "1"]

    def write(self, path: str, text: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_of_use(self) -> None:
        start = self.ready.ReadyStart(self.sup, self.release)
        self.assertFalse(start.there())
        start.save()
        self.sup.snapshots().save.assert_called_once_with(self.ready.NAME)
        self.assertTrue(start.there())
        self.assertFalse(self.ready.ReadyStart(self.sup, None).there())
        self.sup.command.return_value = ["qemu", "-m", "2"]
        self.assertFalse(start.there())
        self.sup.command.return_value = ["qemu", "-m", "1"]
        self.write(self.release, "2")
        self.assertFalse(start.there())
        self.write(self.release, "1")
        self.assertTrue(start.there())
        os.utime(self.image, ns=(1, 1))
        self.assertFalse(start.there())

    def test_not_kept_when_saving_fails(self) -> None:
        start = self.ready.ReadyStart(self.sup, self.release)
        start.save()
        self.sup.snapshots().save.side_effect = RuntimeError("no room")
        with self.assertRaises(RuntimeError):
            start.save()
        self.assertFalse(start.there())

    def test_screen_up(self) -> None:
        start = self.ready.ReadyStart(self.sup, None)
        logo, black = [b"%d" % (n % 30) for n in range(1000)], [b"0"] * 1000
        menu = [b"m%d" % (n % 50) for n in range(1000)]
        moving = [b"x"] * 10 + menu[10:]
        start.boot_picture = logo
        now = [0.0]
        pictures = iter([logo] * 30 + [black] * 30 + [menu, moving] * 60)
        with mock.patch.object(start, "picture", lambda: next(pictures)), mock.patch.object(start, "_cpu", lambda: 0.0), \
                mock.patch.object(self.ready, "time", mock.Mock(
                    monotonic=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))):
            self.assertTrue(start.wait(90.0, lambda: True))
            self.assertAlmostEqual(now[0], 30.0 + self.ready.QUIET, delta=1.0)
            now[0] = 0.0
            pictures = iter([logo] * 100)
            self.assertFalse(start.wait(20.0, lambda: True))
            now[0], start.boot_picture = 0.0, []  # a unit that runs already: any picture that stays
            pictures = iter([menu] * 100)
            self.assertTrue(start.wait(20.0, lambda: True))


class FakePhone:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self.body, self.status = body, status

    def request(self, method: str, path: str, body: bytes = b"", timeout: float = 30.0) -> tuple[int, bytes]:
        return self.status, self.body


class TestPhonePorts(unittest.TestCase):
    def test_fresh_port_each_time(self) -> None:
        import socket
        from types import SimpleNamespace
        from nbtsim.phone import FIRST_PORT, PORTS, SimPhone
        with socket.create_server(("127.0.0.1", 0)) as server:
            phone = SimPhone.__new__(SimPhone)
            phone.sup = SimpleNamespace(  # type: ignore[assignment]
                target=SimpleNamespace(default_ssh_host="127.0.0.1"))
            phone.port = server.getsockname()[1]
            phone._port = PORTS - 2  # over the end of the range and on from its start
            seen = []
            for _ in range(4):
                conn = phone._connect(5.0)
                seen.append(conn.sock.getsockname()[1])
                conn.close()
            self.assertEqual(len(set(seen)), 4)
            self.assertTrue(all(FIRST_PORT <= port < FIRST_PORT + PORTS for port in seen))


class TestUploadToBusyManager(unittest.TestCase):
    """A manager busy with a job of its own answers 403 once or twice, then takes the package."""

    def _install(self, answers: list[int]) -> tuple[list[str], int]:
        from nbtsim import phone as phone_module
        phone = mock.Mock()
        left = iter(answers)
        phone.request = lambda *a, **k: (next(left), b"ERR authentication\n")
        phone.status = lambda: ["STATUS", "installed", "doom 1.0.0"]
        waits: list[float] = []
        with tempfile.NamedTemporaryFile(suffix=".nbt") as package, mock.patch.object(phone_module.time, "sleep", waits.append):
            result = phone_module.install_package(phone, package.name, log=lambda _: None)
        return result, len(waits)

    def test_tried_again(self) -> None:
        self.assertEqual(self._install([403, 403, 202]), (["STATUS", "installed", "doom 1.0.0"], 2))

    def test_given_up(self) -> None:
        self.assertEqual(self._install([403] * 9), (["ERR authentication"], 8))


class TestConnections(unittest.TestCase):
    """What the car plays, by its audio connections (common/sim_conn_proto.h)."""

    CASES = (("input_stereo_3", (), 0), ("input_stereo_3", (0xb8,), 1), ("input_stereo_3", (0x1d0,), 0),
             ("input_stereo_0", (0x1d0,), 1), ("input_stereo_0", (0x1c1, 0xc7), 0), ("input_stereo_0", (0x1d0, 0xb8), 0),
             ("input_mono_0", (0x58,), 1), ("input_mono_0", (0xb8, 0x58), 1), ("input_stereo_9", (), -1))

    def test_heard(self) -> None:
        calls = "".join(f'{{ static const uint16_t id[] = {{ {", ".join(hex(i) for i in ids) or "0"} }}; '
                        f'printf("%d ", sim_input_heard("{name}", id, {len(ids)})); }}\n' for name, ids, _ in self.CASES)
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "t.c")
            with open(source, "w", encoding="utf-8") as fh:
                fh.write(f'#include <stdio.h>\n#include "sim_conn_proto.h"\nint main(void) {{\n{calls}return 0; }}\n')
            subprocess.run(["cc", "-std=gnu99", "-Wall", "-I", os.path.join(ROOT, "common"), "-o", tmp + "/t", source], check=True)
            out = subprocess.run([tmp + "/t"], check=True, capture_output=True, text=True).stdout
        self.assertEqual([int(x) for x in out.split()], [want for _, _, want in self.CASES])


class TestSetup(unittest.TestCase):
    """nbt-sim setup: the folders it takes, what it keeps, the packages it names."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="nbt-sim-setup-")
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        for name, value in (("CONFIG_DIR", self.dir), ("SETTINGS", os.path.join(self.dir, "settings.json"))):
            self.addCleanup(setattr, paths, name, getattr(paths, name))
            setattr(paths, name, value)

    def _file(self, name: str) -> str:
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8"):
            pass
        return path

    def test_settings_keep_what_was_there(self) -> None:
        self.assertEqual(paths.settings(), {})
        paths.save_settings({"qnx": "/q", "firmware": "/f"})
        paths.save_settings({"qnx": "/other"})
        self.assertEqual(paths.settings(), {"qnx": "/other", "firmware": "/f"})

    def test_a_plain_qnx_installation_gets_an_env_file(self) -> None:
        with self.assertRaises(setup_cmd.SetupError):
            setup_cmd.qnx_folder(self.dir)
        self._file("sdp/host/linux/x86/usr/bin/qcc")
        os.makedirs(os.path.join(self.dir, "sdp/target/qnx6"))
        made = setup_cmd.qnx_folder(os.path.join(self.dir, "sdp"))
        out = subprocess.run(["bash", "-c", f'. "{made}/env.sh"; echo "$QNX_TARGET"'], capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), os.path.join(self.dir, "sdp/target/qnx6"))
        self.assertEqual(setup_cmd.qnx_folder(made), made)

    def test_a_wrong_folder_is_named(self) -> None:
        with self.assertRaisesRegex(setup_cmd.SetupError, "HmiMain3D"):
            setup_cmd.firmware_folder(self.dir)
        with self.assertRaisesRegex(setup_cmd.SetupError, "PSdZData"):
            setup_cmd.nbt_folder(self.dir)
        self._file("opt/sys/bin/servicebroker")
        self.assertEqual(setup_cmd.nbt_folder(os.path.join(self.dir, "opt")), os.path.join(self.dir, "opt"))

    def _folders(self, *argv: str) -> tuple[dict, list]:
        parser = argparse.ArgumentParser()
        setup_cmd.add_parser(parser.add_subparsers())
        return setup_cmd.folders(parser.parse_args(["setup", *argv]))

    def test_the_folders_choose_the_units(self) -> None:
        self.addCleanup(paths.DEFAULTS.update, dict(paths.DEFAULTS))
        paths.DEFAULTS["qnx"] = os.path.join(self.dir, "none")
        ask, setup_cmd.ask = setup_cmd.ask, lambda question: None
        self.addCleanup(setattr, setup_cmd, "ask", ask)
        with self.assertRaisesRegex(setup_cmd.SetupError, "--qnx DIR.*--psdzdata DIR"):
            self._folders()
        flash = os.path.join(self.dir, "flash")
        with self.assertRaisesRegex(setup_cmd.SetupError, "swfl_00003bbf"):
            self._folders("--psdzdata", flash)
        for kind, number in setup_cmd.entrynav2_firmware.PACKAGES:
            self._file(f"flash/swe/{kind}/{kind}_{number}.bin.002_174_000")
        # The EntryNav2 needs no QNX.
        self.assertEqual(self._folders("--psdzdata", flash), ({"psdzdata": flash}, ["entrynav2"]))
        with self.assertRaisesRegex(setup_cmd.SetupError, "--qnx DIR"):
            self._folders("--psdzdata", flash, "--units", "nbt")
        self._file("qnx/env.sh")
        self.assertEqual(self._folders("--qnx", os.path.join(self.dir, "qnx"))[1], ["nbt"])
        with self.assertRaisesRegex(setup_cmd.SetupError, "--units: evo2"):
            self._folders("--units", "evo2")
        self.assertNotIn("qnx", setup_cmd.parts(["entrynav2"]))

    def test_nbt_gets_its_idrive_after_an_update(self) -> None:
        """What an older simulator took from the flash data had no iDrive in it."""
        self._file("qnx/env.sh")
        self._file("opt/sys/bin/servicebroker")
        for kind, number in setup_cmd.entrynav2_firmware.PACKAGES:
            self._file(f"flash/swe/{kind}/{kind}_{number}.bin.002_174_000")
        flash, opt = os.path.join(self.dir, "flash"), os.path.join(self.dir, "opt")
        paths.save_settings({"qnx": os.path.join(self.dir, "qnx"), "nbt": opt, "psdzdata": flash})
        with mock.patch.object(setup_cmd, "nbt_folder", side_effect=lambda given: given):
            self.assertEqual(self._folders()[0]["nbt"], flash)
            self.assertEqual(self._folders("--nbt", opt)[0]["nbt"], opt)
            self._file("opt/hmi/bin/HmiMain3D")
            self.assertEqual(self._folders()[0]["nbt"], opt)

    def test_the_install_line_names_the_aur_apart(self) -> None:
        rows = [("bc", "bc", "bc", "bc"), ("x", "gcc-x", "gcc-x", "aur:x-gcc")]
        with mock.patch.object(setup_cmd.shutil, "which", lambda tool, path=None: tool == "pacman"):
            self.assertEqual(setup_cmd.install_line(rows), "sudo pacman -S --needed bc\n  and from the AUR: x-gcc")
        with mock.patch.object(setup_cmd.shutil, "which", lambda tool, path=None: tool == "dnf"):
            self.assertEqual(setup_cmd.install_line(rows), "sudo dnf install bc gcc-x")

    def test_every_package_has_a_name_for_each_system(self) -> None:
        for rows in setup_cmd.PACKAGES.values():
            for row in rows:
                self.assertEqual(len(row), 4, row)
                self.assertTrue(all(row), row)


class TestEntryNav2(unittest.TestCase):
    """The EntryNav2's files out of BMW's packages, its shaders' names, its QEMU command."""

    @staticmethod
    def _record(name: str, mode: int, body: bytes, size: int) -> bytes:
        at = bytearray(40)  # the struct stat's end: mode 28, owner 20, size 12, block size 8 bytes before the path
        struct.pack_into("<5I", at, 12, mode, 1, 0, 0, size)
        struct.pack_into("<I", at, 32, 4096)
        return bytes(at) + b"/tmp/rootfs/" + name.encode() + b"\0" + body

    def test_firmware(self) -> None:
        from nbtsim.entrynav2_firmware import Firmware, FirmwareError, newest_version
        text, plain = b"an iDrive " * 50, b"\x01plain"
        with tempfile.TemporaryDirectory() as swe:
            for folder in ("btld", "swfl"):
                os.mkdir(os.path.join(swe, folder))
            with self.assertRaises(FirmwareError):
                newest_version(swe)
            files = {
                "btld/btld_000034ac": self._record("etc", 0o040755, b"", 0) + self._record("etc/passwd", 0o100644, b"old", 3),
                "swfl/swfl_00003bb8": self._record("etc/passwd", 0o100644, plain, len(plain)),
                "swfl/swfl_00003bbf": self._record("opt/hmi/bin/HmiMain3D", 0o100755, zlib.compress(text), len(text)),
            }
            for name, body in files.items():
                for version in ("002_090_001", "002_174_001"):
                    with open(os.path.join(swe, f"{name}.bin.{version}"), "wb") as fh:
                        fh.write(b"head" + body)
            firmware = Firmware(swe, newest_version(swe))
            self.assertEqual(firmware.version, "002_174")
            self.assertEqual(firmware.read("etc/passwd"), plain)  # the later package's
            self.assertEqual(firmware.read("opt/hmi/bin/HmiMain3D"), text)
            out = os.path.join(swe, "out.tar")
            firmware.write_tar(out, extra={"nbt-sim/init": b"#!"})
            with tarfile.open(out) as tar:
                self.assertEqual({m.name: oct(m.mode) for m in tar if m.isreg()},
                                 {"etc/passwd": "0o644", "opt/hmi/bin/HmiMain3D": "0o755", "nbt-sim/init": "0o755"})
                self.assertIn("opt/hmi", tar.getnames())  # a folder no package lists

    def test_every_shader_has_its_file(self) -> None:
        from nbtsim.entrynav2 import _shaders
        found = _shaders()
        self.assertGreater(len(found), 30)
        self.assertTrue(all(os.path.isfile(path) for path in found.values()))

    def test_qemu_command(self) -> None:
        from nbtsim.entrynav2 import qemu_cmd
        cmd = qemu_cmd(get_target("entrynav2"), "/c", "/r", 2227, "/q", "/s")
        self.assertIn("simshm=32M@0xa0000000", " ".join(cmd))  # behind the 1536 MB
        self.assertEqual(cmd[cmd.index("-m") + 1], "1568")
        self.assertLess(cmd.index("virtio-blk-device,drive=data"), cmd.index("virtio-blk-device,drive=system"))
        self.assertNotIn("wifi", " ".join(cmd))
        cmd = qemu_cmd(get_target("entrynav2"), "/c", "/r", 2227, "/q", "/s", 8227)
        self.assertIn("net=172.16.222.48/28,host=172.16.222.50,dns=172.16.222.51,dhcpstart=172.16.222.52,restrict=on,hostfwd=tcp:127.0.0.1:8227-172.16.222.49:8080", " ".join(cmd))


class TestNbtFirmware(unittest.TestCase):
    """NBT's files out of the flash data's packages (made up here)."""

    # 21717 bytes packed by liblzo2's best compressor: every kind of instruction is in it.
    PACKED = base64.b85decode(
        "8EHgvX?A5G#$W)o0DfQqwg7>FZ2)U0AplEY06&2M`#=CQ9RcD10Bit!139Ds1pso#0396wROtrxU;rl(0li=VI&J{p-!%aNd_Vv?"
        "1pyo@?Ev9m04QMshd=;P3<3QHzhD3$2pRz~F)UI6-rhaZ09ICc4ssv_VFV9g03ZR00!IJ<MG0pB03Zjg17<(~FYE?L1GxuTHSGeb"
        "Kma<y1c)F6r2#x30VV}mSwaNr>NfrfR#q>T2NM%CjtYBw+6&UsVFHCS^a%hI0D}yhG0bfg!gVg~vwlw|1n1DdwXm_c#@X@_H)4~@"
        "2uqaXIiWxRI6(&3IY|LLU;yC-R6qbA2(biJU;w=XFD*R*Hy{Je4z2(ID<ubI001BXK@eMD06E<N+5iA9sR9CE04GKYd3h`{1elm0"
        "20;<bI(-Y{U;sPy0vccdD188SKma){363`D4PQV2H=O|4001;<1euxD5|1DQ*%2QA03ZaR6hA-!C?x<kAObNL?lz$eLjV9E2vrhz"
        "001BbX#`C`05ebk05kw-pQe2ynBDT$i40$Xax=svQ&J(nENOO9{dmLO#(xN4hkixdKy`Xf@nomDnoG<aJ1XgS)B*m=WzY*1?w1f)"
        "Zw(C%AOo@j`udpwzF+__6#=FI08$9r+8_s&733fYSrCRm0JATSj*cy|0NmUvxdJI*04sqTZ2$l$*%nSIVhaENAP1QnR!kr^$OnK;"
        "AO&F-Z~y=`4HqC{O#AygQ5KH?03ZS39<ez|4_IITHX$1Y001wQ3;-Yi00000008Cy03ZMW000000OkMyAOHXW00000<^TX700000"
        "0002y001BW000R903ZMi>927h001}u03ZMW000000OkxXAOHXW00000<^TX7000000002y001BW00000008Cy03ZMW0093003Z?G"
        "p?G;AO{01U0ucZJ")
    SHA256 = "7c0db545aa9a569288fb7e6336d9c8dd7c5c70960206bbbdc6f81b6e6cd4cd23"

    @staticmethod
    def _zipped(blocks: list[tuple[int, bytes]]) -> bytes:
        head = nbt_firmware.ZIP_MAGIC + bytes(20) + struct.pack("<I", sum(size for size, _ in blocks))
        return head + b"".join(struct.pack(">II", size, len(body)) + body for size, body in blocks) + bytes(4)

    def test_a_zipped_program(self) -> None:
        got = nbt_firmware.unlzo((self.PACKED, 21717))
        self.assertEqual(hashlib.sha256(got).hexdigest(), self.SHA256)
        with self.assertRaisesRegex(nbt_firmware.FirmwareError, "a block of"):
            nbt_firmware.unlzo((self.PACKED, 5))
        self.assertEqual(nbt_firmware.unzip(self._zipped([(len(got), self.PACKED), (4, b"rest")])), got + b"rest")
        with self.assertRaisesRegex(nbt_firmware.FirmwareError, "another format"):
            nbt_firmware.unzip(b"\x7fELF" + bytes(60))

    def _package(self, kind: str, number: str, version: str, files: list[tuple[str, str, list[bytes]]]) -> None:
        out = bytearray()
        for index, (path, more, parts) in enumerate(files):
            folder, name = os.path.split(path)
            text = f"TargetPath={folder}/;Name={name};Tag=FIL;{more}CPU=Intel;".encode()
            out += struct.pack("<BHIH", 2, index, len(text), 0) + text
            for part in parts:
                out += struct.pack("<BHIH", 4, index, len(part), 0) + part
        os.makedirs(os.path.join(self.dir, "swe", kind), exist_ok=True)
        with open(os.path.join(self.dir, "swe", kind, f"{kind}_{number}.bin.{version}"), "wb") as fh:
            fh.write(out)

    def test_the_files_and_where_they_go(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="nbt-sim-packages-")
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        opt = nbt_firmware.ROOT + "opt/"
        program = self._zipped([(4, b"\x7fELF"), (6, b" idriv")])
        libraries = [(opt + name, "", [b"library"]) for name in nbt_firmware.NEEDED if name.startswith("sys/lib/")]
        for version in ("003_009_002", "003_013_001"):  # a number, not text: 13 after 9
            self._package("btld", "00001275", version, [
                (opt + "sys/bin/servicebroker", "", [b"broker"]), (opt + "sys/bin/other", "", [b"no"]),
                (nbt_firmware.ROOT + "lib/libsocket.so.3", "", [b"socket"]), (nbt_firmware.ROOT + "lib/libc.so.3", "", [b"no"]),
                *libraries])
            self._package("swfl", "00001e6b", version, [(opt + "nav/map", "", [b"no"])])
            self._package("swfl", "000021d2", version, [
                (opt + "hmi/bin/zipped/HmiMain3D", "", [program[:20], program[20:50]]),
                (opt + "hmi/bin/zipped/HmiMain3D", "Append=On;", [program[50:]]),
                (opt + "hmi/data/ro/version.txt", "", [version.encode()])])
            self._package("swfl", "00001280", version, [(opt + "hmi/data/ro/empty", "", [])])
        out = os.path.join(self.dir, "opt")
        os.makedirs(os.path.join(out, "left/from/before"))
        self.assertEqual(nbt_firmware.extract(os.path.join(self.dir, "swe"), out), "003_013")
        found = {os.path.relpath(os.path.join(folder, name), out) for folder, _, names in os.walk(out) for name in names}
        self.assertEqual(found, {*nbt_firmware.NEEDED, "sys/lib/libsocket.so.3", "hmi/data/ro/version.txt", "hmi/data/ro/empty"})
        with open(os.path.join(out, "hmi/bin/HmiMain3D"), "rb") as fh:
            self.assertEqual(fh.read(), b"\x7fELF idriv")
        self.assertTrue(os.access(os.path.join(out, "hmi/bin/HmiMain3D"), os.X_OK))
        self.assertTrue(paths.has_idrive(out))
        self.assertEqual(nbt_firmware.extract(os.path.join(self.dir, "swe"), out, "003_009"), "003_009")
        with self.assertRaisesRegex(nbt_firmware.FirmwareError, "00001280|000021d2"):
            nbt_firmware.extract(os.path.join(self.dir, "swe"), out, "004")
        for kind, number in nbt_firmware.PACKAGES:
            self._package(kind, number, "003_014_000", [(opt + "hmi/other", "", [b"no"])])
        with self.assertRaisesRegex(nbt_firmware.FirmwareError, "no hmi/bin/HmiMain3D"):
            nbt_firmware.extract(os.path.join(self.dir, "swe"), out)
        self.assertTrue(paths.has_idrive(out), "what was there stays")


class TestKnownProblems(unittest.TestCase):
    ENTRY = {"app": "demo", "version": "1.0.0", "targets": ["evo"], "problem": "starves the unit", "why": "its own work"}

    def row(self, **change) -> dict:
        return {"package": "demo-1.0.0.nbt", "app": "demo", "installed": True, "started": True, "running": True,
                "low": 0.4, "sound": 100, "unheard": 5, "source_back": True, **change}

    def test_problems(self) -> None:
        from nbtsim.known import problems

        self.assertEqual(problems(self.row()), [])
        self.assertEqual(problems(self.row(installed=False, started=False)), ["not installed"])
        self.assertEqual(problems(self.row(low=None, running=False)), ["ended by itself", "starves the unit"])
        self.assertEqual(problems(self.row(sound=0, unheard=9000, source_back=False)),
                         ["not heard", "driver's source not back"])
        self.assertEqual(problems(self.row(source_back=None)), [])
        self.assertEqual(problems(self.row(source_back=None, broke_off=True)), ["check broke off"])
        self.assertEqual(problems(self.row(low=None, broke_off=True)), ["starves the unit"])
        self.assertEqual(problems(self.row(low=12.6)), ["starves the unit"])  # done, but iDrive could hardly be used
        self.assertEqual(problems(self.row(low=0.8)), [])

    def test_only_that_version_unit_and_problem(self) -> None:
        from nbtsim.known import split, version_of

        starved = self.row(low=None)
        self.assertEqual(split(starved, "evo", [self.ENTRY]), ([], ["starves the unit"], []))
        self.assertEqual(split(starved, "nbt", [self.ENTRY])[0], ["starves the unit"])
        self.assertEqual(split(self.row(low=None, package="demo-1.0.1.nbt"), "evo", [self.ENTRY])[0], ["starves the unit"])
        self.assertEqual(split(self.row(low=None, running=False), "evo", [self.ENTRY]),
                         (["ended by itself"], ["starves the unit"], []))
        self.assertEqual(split(self.row(), "evo", [self.ENTRY]), ([], [], ["starves the unit"]))
        self.assertEqual(version_of("doom-1.4.0-x86.nbt"), "1.4.0")
        self.assertEqual(version_of("doom-1.5.0-entrynav2.nbt"), "1.5.0")

    def test_made_for_another_unit(self) -> None:
        from nbtsim.known import for_other_unit

        said = "failed Package rejected: this application is for another head unit"
        self.assertTrue(for_other_unit("gauges-0.21.1.nbt", "entrynav2", said))
        self.assertFalse(for_other_unit("gauges-0.21.1.nbt", "evo", said))
        self.assertFalse(for_other_unit("gauges-0.22.0-entrynav2.nbt", "entrynav2", said))
        self.assertFalse(for_other_unit("gauges-0.21.1.nbt", "entrynav2", "failed Package rejected"))

    def test_the_list(self) -> None:
        from nbtsim import known

        self.assertTrue(known.load())
        self.assertTrue(known.of_manager(known.FOCUS, "0.53.2", "nbt"))
        self.assertTrue(known.of_manager(known.INTERRUPTED, "0.57.4", "nbt"))
        self.assertFalse(known.of_manager(known.INTERRUPTED, "0.58.0", "nbt"))
        self.assertFalse(known.of_manager(known.FOCUS, "0.53.2", "evo") or known.of_manager(known.FOCUS, "0.53.3", "nbt"))


class TestInterruptions(unittest.TestCase):
    """interrupt.py: what the car puts over an application."""

    def check(self, target: str, **unit: object) -> tuple[list[str], list[str]]:
        """What it finds wrong with a unit that does as told, but for `unit`; the car's commands."""
        from nbtsim import drive, interrupt
        told: list[str] = []
        screens = {"reverse on": interrupt.PARKING, "call ring Anna": interrupt.RINGING, "push": interrupt.IN_CALL}
        over = lambda: told and told[-1] in screens  # noqa: E731
        files = {interrupt.IDRIVE_TRACE: lambda: "".join(
            {"guidance on": interrupt.PROMPT_BEGINS, "guidance off": interrupt.PROMPT_ENDS}.get(t, "") + "\n" for t in told)}
        runs = unit.get("runs", lambda told: True)
        fakes = {"gui_live": lambda sup: not over(), "running": lambda sup, app: runs(told), "log_end": lambda sup: 0,  # type: ignore[operator]
                 "log_since": lambda sup, since: "handing the panel to doom", "open_app": lambda sup, app: None,
                 "leave_app": lambda sup, gone: 1.0,
                 "state": lambda sup: screens[told[-1]].get(target) if over() else 0}
        fakes.update(unit.get("drive", {}))  # type: ignore[call-overload]
        with contextlib.ExitStack() as stack:
            for name, fake in fakes.items():
                stack.enter_context(mock.patch.object(drive, name, fake))
            stack.enter_context(mock.patch.object(interrupt, "ctl", lambda sup, step: told.append(step)))
            stack.enter_context(mock.patch.object(interrupt, "wait_for", lambda ready, *times: ready()))
            stack.enter_context(mock.patch.object(interrupt.time, "sleep", lambda seconds: None))
            stack.enter_context(mock.patch.object(interrupt, "ssh_rc", lambda sup, command, **more: (
                0, next((text() for path, text in files.items() if path in command), ""), "")))
            heard = iter(range(1, 1000))
            wrong = getattr(interrupt, str(unit.get("what", "check")))(mock.Mock(target=get_target(target)), "doom", unit.get("sound", lambda: next(heard)))  # type: ignore[arg-type]
        return wrong, told

    def test_an_application_that_comes_back(self) -> None:
        for target in ("evo", "nbt", "entrynav2"):
            wrong, told = self.check(target)
            self.assertEqual(wrong, [], target)
            self.assertEqual(told[:7], ["reverse on", "reverse off", "call ring Anna", "call end", "call ring Anna", "push", "call end"])
            self.assertEqual("guidance on" in told, target == "evo")

    def test_what_goes_wrong_is_said(self) -> None:
        from nbtsim import interrupt, known
        wrong, _ = self.check("nbt", runs=lambda told: told[-1:] != ["reverse off"])
        self.assertEqual(wrong, [f"after reverse gear: doom {interrupt.ENDED}: "])
        wrong, _ = self.check("nbt", sound=lambda: 5)
        self.assertEqual([w.split(": ")[1] for w in wrong], ["doom came back without its sound"] * 3)
        wrong, _ = self.check("nbt", drive={"gui_live": lambda sup: True})
        self.assertEqual(wrong[0], "reverse gear: doom keeps the screen")
        wrong, told = self.check("evo", drive={"state": lambda sup: 1})
        self.assertIn("iDrive shows 1, not its screen for it (692)", wrong[0])
        self.assertEqual(told[:2], ["reverse on", "reverse off"])  # not left in reverse
        self.assertIn(known.INTERRUPTED, known.PROBLEMS)
        self.assertNotIn(interrupt.ENDED, wrong[0])

    def test_reverse_gear_again_and_again(self) -> None:
        from nbtsim import interrupt
        wrong, told = self.check("nbt", what="again")
        self.assertEqual((wrong, told), ([], ["reverse on", "reverse off"] * 6))
        fourth = lambda told: told.count("reverse off") != 4 or told[-1] != "reverse off"  # noqa: E731
        wrong, _ = self.check("nbt", what="again", runs=fourth)
        self.assertEqual(wrong, [f"after reverse gear: doom {interrupt.ENDED}: "])

    def test_a_setting_is_put_back(self) -> None:
        from nbtsim import interrupt
        for there in (0, 1):
            given: list[tuple[str, bytes]] = []

            def shell(sup: object, command: str, stdin_data: bytes = b"", there: int = there) -> tuple[int, str, str]:
                given.append((command, stdin_data))
                return there, "" if there else "off\n", ""

            with mock.patch.object(interrupt, "ssh_rc", shell), interrupt.setting(mock.Mock(), "/x", "g30"):
                self.assertEqual(given[-1], ("umask 077; cat > /x", b"g30\n"))
            self.assertEqual(given[-1], ("rm -f /x", b"") if there else ("cat > /x", b"off\n"))


class TestCluster(unittest.TestCase):
    """guest/common/sim_kombi.c, built for this PC."""

    def test_what_the_driver_reads(self) -> None:
        import socket
        import struct
        import time
        with tempfile.TemporaryDirectory() as folder:
            program, address = os.path.join(folder, "sim-kombi-test"), "127.77.0.1"
            subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", "-Wno-format-truncation", "-o", program,
                            os.path.join(ROOT, "guest", "common", "sim_kombi.c")], check=True)
            cluster = subprocess.Popen([program, address, folder], stdout=subprocess.DEVNULL)
            try:
                for _ in range(100):
                    try:
                        link = socket.create_connection((address, 30502), 1.0)
                        break
                    except OSError:
                        time.sleep(0.02)

                def request(method: int, body: bytes) -> None:
                    link.sendall(struct.pack(">HHIIBBBB", 0xb006, method, len(body) + 8, 1, 1, 1, 0, 0) + body)
                    self.assertEqual(link.recv(16, socket.MSG_WAITALL)[14:], b"\x80\0")  # answered, no error

                def record(method: int, kind: int, fields: bytes) -> None:
                    request(method, bytes(4) + bytes([kind]) + bytes(17) + fields)

                def begin(text: str) -> None:
                    record(9, 17, bytes(8))
                    record(9, 33, bytes(8) + b"\1")
                    record(3, 3, bytes(2) + bytes(4) + b"\xfe\xff" + text.encode("utf-16-be") + bytes(2))
                    record(12, 32, struct.pack(">I", 1) + bytes(4))
                    record(9, 33, bytes(8) + b"\2")

                def end() -> None:
                    for state in (7, 5, 0):
                        record(9, 33, bytes(8) + bytes([state]))
                    record(12, 32, bytes(8))
                    record(9, 17, bytes(8))

                def shown() -> str:
                    with open(os.path.join(folder, "sim-kombi"), encoding="utf-8") as fh:
                        return fh.read().strip()

                begin("3000 RPM D4")
                self.assertEqual(shown(), "3000 RPM D4")
                end()
                self.assertEqual(shown(), "")
                begin("again")
                self.assertEqual(shown(), "again")
                record(9, 33, bytes(8) + bytes(1))  # not ended whole, as a car's: the next is not shown
                begin("lost")
                self.assertEqual(shown(), "")
                open(os.path.join(folder, "sim-kombi.again"), "w").close()  # switched off and on
                for _ in range(100):
                    if not os.path.exists(os.path.join(folder, "sim-kombi.again")):
                        break
                    time.sleep(0.02)
                begin("new")
                self.assertEqual(shown(), "new")
                link.close()
            finally:
                cluster.kill()
                cluster.wait()


class TestLanguages(unittest.TestCase):
    """A text cut off for want of room, from the screen alone (languages.py)."""
    # The end of a title and of a small grey line, as the manager drew them.
    TITLE = """
        ............######+....................................
        ...........######......................................
        ..........+#####+......................................
        .........######+.......................................
        ........+#####.........................................
        .......######+.........................................
        ......######...........................................
        .....######............................................
        ....######+............................................
        ..+######..............................................
        .+######+..............................................
        .#######+..............................................
        #########..............................................
        ##########+............................................
        ####+######............................................
        ##+...#####+...........................................
        ##....+#####...........................................
        #......######+.........................................
        ........######.........................................
        .........#####+.........###.......++##+.......###+.....
        .........+######.......#####+.....#####......#####+....
        ..........+#####......#######....+#####+....+######....
        ...........+#####.....#######....+######....#######....
        ............#####+....+######....+#####+....+######....
        ............+######....#####+.....#####......+####+....
        .............+#####.....+##........+#++.......+##......"""
    HINT = """
        .........+++#++.................................
        .......++#######+...............................
        ......+##+....+##+..............................
        .....++#+......++#+.............................
        .....##+........+##.............................
        .....##..........+#+............................
        ....+##..........+#+............................
        ....+##..........+#+............................
        .....##..........+#+............................
        .....##..........##.............................
        .....##+........+##.............................
        .....++#+......++#+.....+....+#+...++...........
        ......+###+..++##+....++#+...+##...###..........
        ........++#####++......+#+...+#+...##+..........
        ..........+++++.........+....++....++..........."""

    def draw(self, text: str) -> bytes:
        width, height = 200, 80
        rows = [bytearray(bytes((22, 22, 22, 255)) * width) for _ in range(height)]
        for y, line in enumerate(text.split(), 30):
            for x, point in enumerate(line, 40):
                rows[y][4 * x:4 * x + 3] = bytes([{".": 22, "+": 120, "#": 250}[point]]) * 3
        head = b"BM" + bytes(8) + struct.pack("<IIiiHHI", 54, 40, width, -height, 1, 32, 0) + bytes(20)
        return head + b"".join(rows)

    def test_a_text_that_ends_in_dots(self) -> None:
        self.assertEqual(languages.shortened(self.draw(self.TITLE)), [(64, 49)])
        self.assertEqual(languages.shortened(self.draw(self.HINT)), [(62, 41)])

    def test_what_is_no_shortened_text(self) -> None:
        lines = self.TITLE.split()
        alone = "\n".join("." * 20 + line[20:] for line in lines)
        self.assertEqual(languages.shortened(self.draw(alone)), [], "dots without a word")
        two = "\n".join(line[:43] + "." * 12 for line in lines)
        self.assertEqual(languages.shortened(self.draw(two)), [], "two dots")
        on = "\n".join(line[:51] + "####" for line in lines)
        self.assertEqual(languages.shortened(self.draw(on)), [], "a text that goes on")
        under = "\n".join([lines[0][:20] + "#" * 30 + "....."] * 8 + lines[8:])
        self.assertEqual(languages.shortened(self.draw(under)), [], "something above them")

    def test_every_language_and_page_once(self) -> None:
        self.assertEqual(len(languages.NUMBERS), 13)
        self.assertEqual(len(set(languages.NUMBERS.values())), 13)
        pages = [page for page, _, _ in languages.WALK if page]
        self.assertEqual(len(pages), len(set(pages)))
        for page, code in languages.CUT:
            self.assertIn(page, pages)
            self.assertIn(code, languages.NUMBERS)

    def test_a_large_turn_goes_in_parts(self) -> None:
        self.assertEqual([use.turns(n) for n in (1, 6, 8, -13)], [[1], [6], [6, 2], [-6, -6, -1]])


class TestServices(unittest.TestCase):
    def test_a_background_service_is_not_the_application(self) -> None:
        # Sweep of 28 Dec 2026: HA Bridge's service, there since its install, was taken for the application
        # left running unseen, and for one that BACK does not end.
        from nbtsim import drive, interrupt
        slot, app = "/var/opt/nbt-manager/manager/slots/0/worker", "/var/opt/nbt-manager/apps/ha-bridge/bin/app"
        service = f"  2158625 {slot} --service ha-bridge --started-fd 3\n  2162720 {app}\n"
        after_boot = service.replace("--service", "--service-auto")
        host = f"  2154525 {slot} --host ha-bridge --started-fd 3\n  2158623 {app}\n"
        for listing, there in ((service, False), (after_boot, False), (host, True), (service + host, True), (f" 7 {app}\n", True),
                               (service + host.replace("ha-bridge", "doom"), False), ("", False)):
            self.assertEqual(drive.listed_running(listing, "ha-bridge"), there, listing)
        self.assertEqual(interrupt.services(after_boot), ["2158625"])

    def test_the_services_are_found(self) -> None:
        from nbtsim import interrupt
        qnx = ("  1867800 /var/opt/nbt-manager/manager/slots/0/worker --door --ready-fd 3\n"
               "  5443619 /var/opt/nbt-manager/manager/slots/0/worker --service compass --started-fd 3\n"
               "  5447714 /var/opt/nbt-manager/apps/compass/bin/app --ready-fd 3 --lease-fd 4\n")
        linux = "root       812     1  0 13:05 ?  00:00:01 /var/opt/nbt-manager/manager/slots/0/worker --service ha-bridge --started-fd 3\n"
        self.assertEqual(interrupt.services(qnx), ["5443619"])
        self.assertEqual(interrupt.services(linux), ["812"])


    def test_a_unit_without_time_is_seen(self) -> None:
        from nbtsim import interrupt
        line = "{0}.259 host[{0}] host doom: away {1} ms; the application's time limits start again\n"
        self.assertTrue(interrupt.stood_still("".join(line.format(s, 1200) for s in range(970, 975))))
        self.assertFalse(interrupt.stood_still("".join(line.format(970, 1200) for _ in range(9))), "one time, many processes")
        self.assertFalse(interrupt.stood_still("".join(line.format(s, 900) for s in range(970, 990))))


class TestOpenFromIdrive(unittest.TestCase):
    """The knob looks for the manager's entry only in the menu that has it."""

    def opened(self, states: list) -> list:
        from nbtsim import drive
        menu, said = drive.MEDIA["evo"], []
        sup = mock.Mock()
        sup.target.id = "evo"
        left = iter(states)

        def ctl(_sup, command):
            said.append(command)
            if command == "push":
                self.now = next(left)

        def main_menu(_sup):
            said.append("main menu")
            self.now = 1

        self.now = 1
        with mock.patch.multiple(drive, state=lambda sup: self.now, ctl=ctl, main_menu=main_menu, time=mock.Mock(monotonic=lambda: 0.0),
                                 wait_for=lambda done, *a: done(), context=lambda sup: (self.now, 7, 0) if self.now != menu else (menu, 7, 0),
                                 gui_live=lambda sup: True):
            try:
                drive._open_qnx(sup, 7, lambda: None)
            except RuntimeError as exc:
                said.append(str(exc))
        return said

    def test_a_press_that_led_elsewhere_starts_from_the_main_menu_again(self) -> None:
        from nbtsim import drive
        menu = drive.MEDIA["evo"]
        said = self.opened([634, 634, 634, menu, menu])
        self.assertEqual(said.count("main menu"), 2)
        self.assertEqual(said[-1], "push")  # on the entry, in its menu

    def test_a_menu_never_reached_is_said_at_once(self) -> None:
        said = self.opened([634] * 12)
        self.assertEqual(said.count("main menu"), 3)
        self.assertIn("was not reached (iDrive at (634", said[-1])


class TestGraphicsLost(unittest.TestCase):
    """1 January 2027: this computer's graphics card was reset in a release check, nbt-sim-gpu died, and
    the sweep stood for minutes on commands the unit could no longer answer."""

    def setUp(self) -> None:
        from nbtsim import qemu
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.sup = qemu.SimSupervisor(get_target("evo"), cache_root=self.folder.name, ssh_port=9)
        gpu = GpuDaemon(shm_path="", ctrl_sock=os.path.join(self.folder.name, "gpu.sock"),
                        log_path=os.path.join(self.folder.name, "gpu.log"))
        with open(gpu.log_path, "w", encoding="utf-8") as log:
            log.write("nbt-sim-gpu: amdgpu: The CS has been cancelled because the context is lost.\n")
        gpu.proc = subprocess.Popen(["sleep", "60"])
        self.sup.gpu = gpu
        self.sup.proc = subprocess.Popen(["sleep", "60"], stdout=subprocess.PIPE)
        for proc in (gpu.proc, self.sup.proc):
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
        self.addCleanup(self.sup.proc.stdout.close)

    def test_the_unit_ends_with_its_graphics(self) -> None:
        from nbtsim.manager import ssh_rc
        reader = threading.Thread(target=self.sup._serial_loop, daemon=True)
        reader.start()
        time.sleep(0.4)
        self.assertEqual(self.sup.graphics_lost(), "")
        self.assertIsNone(self.sup.proc.poll())
        self.sup.gpu.proc.kill()
        self.sup.gpu.proc.wait()
        self.assertEqual(self.sup.proc.wait(3), -9)  # a command that waits for the unit ends with it
        reader.join(3)
        with self.assertRaisesRegex(RuntimeError, r"graphics process ended \(-9\): .*context is lost.*journalctl"):
            ssh_rc(self.sup, "true", timeout=10)
        with self.assertRaisesRegex(RuntimeError, "graphics process ended"):
            self.sup.wait_for_boot(timeout=10)

    def test_not_when_it_was_meant(self) -> None:
        self.sup.gpu.proc.kill()
        self.sup.gpu.proc.wait()
        self.assertNotEqual(self.sup.graphics_lost(), "")
        self.sup.stopping = True
        self.assertEqual(self.sup.graphics_lost(), "")
        self.sup.stopping = False
        self.sup.headless_gpu = False  # a window is closed by its user
        self.assertEqual(self.sup.graphics_lost(), "")


class TestStall(unittest.TestCase):
    """A unit that stood still (stall.py): the menu that left and came back is seen, by any of its ways."""

    def held(self, said: str, live: bool = True) -> str:
        from nbtsim import stall
        with mock.patch.multiple(stall.drive, open_manager=mock.Mock(), log_end=lambda sup: 0,
                                 log_since=lambda sup, before: said, gui_live=lambda sup: live), \
                mock.patch.object(stall, "ssh_rc", return_value=(0, "held\n" * stall.PROCESSORS, "")), \
                mock.patch.object(stall.time, "sleep"):
            return stall.check(mock.Mock())

    def test_the_menu_that_stays(self) -> None:
        self.assertEqual(self.held("590.064 launcher[1] away 10366 ms; the GUI's time limits start again\n"), "")

    def test_the_menu_that_left(self) -> None:
        self.assertIn("ended and started again", self.held("manager GUI heartbeat or lease lost\n"))
        self.assertIn("is gone", self.held("", live=False))
        # NBT Manager 0.57.1: its process was there again, hidden, and the check passed.
        for line in ("590.076 gui[1] worker channel lost; closing so the launcher restarts both",
                     "590.241 launcher[1] manager GUI exited with status 1; restart in 500 ms",
                     "590.213 launcher[1] crash report manager: 1 in slot 0 (manager GUI exited with status 1)"):
            self.assertIn("gave up", self.held(line + "\n"), line)


class TestSlowDisk(unittest.TestCase):
    """A disk that takes its time (slow_disk.py): what it did to the menu is seen, and the disk is let go."""

    def slowed(self, said: str = "", live: bool = True, knob: str = "turned\n") -> tuple[str, list[int]]:
        from nbtsim import slow_disk
        limits: list[int] = []
        with mock.patch.multiple(slow_disk.drive, main_menu=mock.Mock(), open_manager=mock.Mock(),
                                 log_end=lambda sup: "", log_since=lambda sup, before: said,
                                 gui_live=lambda sup: live), \
                mock.patch.multiple(slow_disk, drives=lambda sup: ["sda0"],
                                    ssh_rc=mock.Mock(return_value=(0, knob, "")),
                                    limit=lambda sup, names, operations: limits.append(operations)), \
                mock.patch.object(slow_disk.time, "sleep"):
            return slow_disk.check(mock.Mock()), limits

    def test_the_menu_that_stays(self) -> None:
        from nbtsim import slow_disk
        self.assertEqual(self.slowed(), ("", [slow_disk.OPERATIONS, 0] * slow_disk.TIMES))

    def test_the_menu_that_left_or_stood_still(self) -> None:
        for line in ("590.076 gui[1] worker channel lost; closing so the launcher restarts both",
                     "590.213 launcher[1] manager GUI heartbeat or lease lost"):
            wrong, limits = self.slowed(line + "\n")
            self.assertIn("ended or started again", wrong)
            self.assertEqual(limits[-1], 0)
        self.assertIn("is gone", self.slowed(live=False)[0])
        self.assertIn("did not take the knob", self.slowed(knob="unread\nturned\n")[0])
        with self.assertRaisesRegex(RuntimeError, "not turned"):
            self.slowed(knob="")

    def test_every_drive_of_the_unit(self) -> None:
        from nbtsim import slow_disk
        sup = mock.MagicMock()
        q = sup.qmp.return_value.__enter__.return_value
        q.execute.return_value = [{"device": "sda0", "inserted": {}}, {"device": "sda1", "inserted": {"ro": False}},
                                  {"device": "", "inserted": {"ro": False}}]
        self.assertEqual(slow_disk.drives(sup), ["sda1"])
        slow_disk.limit(sup, ["sda1"], 2)
        self.assertEqual(q.execute.call_args.args[1]["iops"], 2)


class TestUpdate(unittest.TestCase):
    """An owner's update (update.py): where it comes from, and that a loss is seen."""

    def test_the_release_before(self) -> None:
        def release(version: str, beta: bool, *suffixes: str) -> dict:
            return {"tag_name": f"v{version}", "prerelease": beta,
                    "assets": [{"name": f"nbt-manager-{version}{s}.nbtr"} for s in suffixes]}

        published = [release("0.56.1", True, "", "-x86"), release("0.9.0", False, ""), release("0.43.0", False, ""),
                     release("0.56.0", True, "", "-x86"), {"tag_name": "nbt-test-1", "prerelease": True, "assets": []}]
        self.assertEqual(update.pick(published, "evo", "0.56.1"), "0.43.0", "the newest stable one")
        self.assertEqual(update.pick(published, "nbt", "0.56.1"), "0.56.0", "none is stable there: the newest beta")
        self.assertEqual(update.pick(published, "evo", "0.43.0"), "0.9.0")
        self.assertEqual(update.pick(published, "entrynav2", "0.56.1"), "")
        from nbtsim.manager import number_of
        # A checkout's build, sim-<commit>, by its sequence: the unit names it so, and it comes after every release.
        self.assertEqual((number_of(56001), number_of(1798207193)), ("0.56.1", "1798.207.193"))
        self.assertEqual(update.pick(published, "evo", number_of(1798207193)), "0.43.0")

    def test_the_version_after_is_the_same_file_signed_again(self) -> None:
        from nbtsim import patch

        manifest = b"version=1.0\nsequence=7\napp_version=1.0\n"
        raw = b"NBTRLS3\n" + struct.pack(">II", len(manifest), 384) + manifest + b"s" * 384 + b"payload"
        with tempfile.TemporaryDirectory() as folder:
            old, new = os.path.join(folder, "old"), os.path.join(folder, "new")
            with open(old, "wb") as fh:
                fh.write(raw)
            with mock.patch.object(patch, "signed", side_effect=lambda data, key: b"t" * 384) as signed:
                patch.following(old, "key", new, sequence="10", version="1.1")
                with self.assertRaises(RuntimeError):
                    patch.following(old, "key", new, platform="other")
            head = b"NBTRLS3\n" + struct.pack(">II", len(manifest) + 1, 384) + b"version=1.1\nsequence=10\napp_version=1.0\n"
            self.assertEqual(signed.call_args.args, (head, "key"))
            with open(new, "rb") as fh:
                self.assertEqual(fh.read(), head + b"t" * 384 + b"payload")

    def test_the_owners_files(self) -> None:
        text = "@@ manager/theme\nmini\n\n@@ manager/debug.log\n1.0 x\n\n@@ data/doom/settings\nNBTVALUES1\nsound=on\n\n"
        with mock.patch.object(update, "ssh_rc", return_value=(0, text, "")):
            self.assertEqual(update.kept(mock.Mock()), {"manager/theme": "mini", "data/doom/settings": "NBTVALUES1\nsound=on"})

    def test_sent_again_when_the_old_manager_closes(self) -> None:
        done, lost = ["DONE", "installed"], http.client.RemoteDisconnected("closed")
        for answers, live, tries in (([lost, done], False, 2), ([lost, lost, lost], False, 3), ([lost, done], True, 1)):
            install = mock.Mock(side_effect=answers)
            with mock.patch.multiple(update, open_manager=mock.Mock(), install_package=install,
                                     release_info=lambda path: (0, {"version": "2.0.0", "sequence": "2000000"}), installed_version=lambda sup: "2.0.0"), \
                    mock.patch.object(update.drive, "gui_live", side_effect=[live, live, live, True, True] if live else None,
                                      return_value=False), \
                    mock.patch.object(update, "wait_for", return_value=True), contextlib.redirect_stdout(io.StringIO()):
                if tries == 2:
                    update.send(mock.Mock(), mock.Mock(), "x.nbtr")
                else:
                    self.assertRaises(http.client.RemoteDisconnected, update.send, mock.Mock(), mock.Mock(), "x.nbtr")
            self.assertEqual(install.call_count, tries)

    def test_a_checkouts_build_is_known_by_its_sequence(self) -> None:
        build = (0, {"version": "sim-4e82b75", "sequence": "1798207193"})
        for now, taken in (("1798.207.193", True), ("0.56.1", False)):
            with mock.patch.multiple(update, open_manager=mock.Mock(), install_package=lambda *a, **k: ["DONE", "installed"],
                                     release_info=lambda path: build, installed_version=lambda sup, now=now: now,
                                     wait_for=lambda done, seconds: done()), \
                    mock.patch.object(update.drive, "gui_live", return_value=True):
                if taken:
                    update.send(mock.Mock(), mock.Mock(), "x.nbtr")
                else:
                    self.assertRaises(RuntimeError, update.send, mock.Mock(), mock.Mock(), "x.nbtr")

    def test_a_loss_is_said(self) -> None:
        phone = mock.Mock()
        phone.request.return_value = (200, b"MANAGER\t0.56.0\t56000\tNBTRLS1\n")
        phone.apps.return_value = {}
        with mock.patch.multiple(update, kept=lambda sup: {"manager/theme": "bmw"}, open_manager=mock.Mock(),
                                 installed_version=lambda sup: "0.56.0"), \
                mock.patch.object(update.drive, "manager_log", return_value="1.0 language auto, iDrive 2, shown en\n"):
            found = update.wrong(mock.Mock(), phone, "doom", {"manager/theme": "mini", "trust/phones/a.conf": "x"}, "0.56.1")
        for what in ("theme has changed", "a.conf is gone", "is 0.56.0, not 0.56.1", "phone", "doom is not listed", "French"):
            self.assertTrue(any(what in line for line in found), f"{what}: {found}")
        self.assertEqual(len(found), 6)


class TestBuilds(unittest.TestCase):
    def test_the_units_of_a_release_check_have_ports_of_their_own(self):
        """They run side by side: evo-guard once had the port of the EntryNav2's gate."""
        import ast

        from nbtsim.targets import get_target

        def number(script: str, name: str):
            text = open(os.path.join(ROOT, script), encoding="utf-8").read()
            return ast.literal_eval(re.search(rf"^{name} = (\{{.*?\}}|\d+)", text, re.M).group(1))

        def after(script: str) -> int:
            text = open(os.path.join(ROOT, "tests", script), encoding="utf-8").read()
            return int(re.search(r"default_ssh_port \+ (\d+)", text).group(1))

        beside, update = number("tools/app_sweep.py", "BESIDE"), after("verify_update.py")
        offsets = {"evo": [0, after("verify_manager.py"), update, beside, *number("tests/verify_start_guard.py", "PARTS").values()],
                   "nbt": [0, after("verify_nbt.py"), after("verify_nbt_idrive.py"), update, beside],
                   "entrynav2": [0, after("verify_entrynav2_manager.py"), update, beside]}
        ports = [get_target(unit).default_ssh_port + n for unit, all_of_it in offsets.items() for n in all_of_it]
        self.assertEqual(len(ports), len(set(ports)), sorted(ports))

    def test_a_commits_build_keeps_what_is_used(self) -> None:
        from nbtsim import release_check

        gate = release_check._manager_gate()
        with tempfile.TemporaryDirectory() as folder:
            for name, left in (("abc1234-x86", {"gui", "dist"}), ("abc1234-dirty-x86", {"gui", "a.o", "a.d", "lib.a", "dist"})):
                out = os.path.join(folder, name)
                os.makedirs(os.path.join(out, "build", "gui.d"))
                for file in ("gui", "a.o", "a.d", "lib.a", "dist"):
                    open(os.path.join(out, "build", file), "w").close()
                with mock.patch.object(gate, "_build", return_value=(out, "x.nbtr")):
                    self.assertEqual(gate.build("checkout", "nbt"), "x.nbtr")
                self.assertEqual({f for f in os.listdir(os.path.join(out, "build")) if f != "gui.d"}, left)


    def test_old_builds_go(self) -> None:
        from nbtsim import release_check

        gate = release_check._manager_gate()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()):
            for name, hours in (("abc1234", 30), ("abc1234-x86", 2), ("abc1235-dirty-entrynav2", 30), ("abc1236", 30), ("my-notes", 99)):
                os.makedirs(os.path.join(folder, name, "dist"))
                os.utime(os.path.join(folder, name), (time.time() - hours * 3600,) * 2)
            running = subprocess.Popen(["sleep", "60"], env=dict(os.environ, NBT_SIM_EVO_RELEASE=os.path.join(folder, "abc1236", "dist", "m")))
            try:
                time.sleep(0.2)
                self.assertEqual(gate.clean(folder), ["abc1234", "abc1235-dirty-entrynav2"])
            finally:
                running.kill()
                running.wait()
            self.assertEqual(sorted(os.listdir(folder)), ["abc1234-x86", "abc1236", "my-notes"])


class TestInit(unittest.TestCase):
    def test_programs_are_loaded_whole(self) -> None:
        """Paged in from the USB disk, iDrive and the disk driver wait for each other for good."""
        for unit in ("evo", "nbt"):
            with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "guest", unit, "image.head.in"), encoding="utf-8") as fh:
                kernel = [line for line in fh if " procnto-smp" in line]
            self.assertEqual([line.split("procnto-smp")[1].split() for line in kernel], [["-mL"]], unit)

    def test_builds_take_turns(self):
        """Two units set up at once: their builds share the sources' folder."""
        import threading
        from unittest import mock
        from nbtsim import paths
        busy, most = [], []

        def build(*_args, **_kw):
            busy.append(1)
            most.append(len(busy))
            time.sleep(0.05)
            busy.pop()
        with tempfile.TemporaryDirectory() as root, mock.patch.object(paths, "ROOT", root), \
                mock.patch.object(paths.subprocess, "run", build):
            units = [threading.Thread(target=paths.make, args=(f"TARGET={u}",)) for u in ("evo", "nbt", "entrynav2")]
            for u in units:
                u.start()
            for u in units:
                u.join()
        self.assertEqual(most, [1, 1, 1])

    def test_a_file_mkifs_does_not_find_is_an_error(self) -> None:
        from nbtsim.init_cmd import lacks_files
        self.assertTrue(lacks_files("Warning: Host file '/w/sim-kombi' missing.\n"))
        self.assertFalse(lacks_files("Warning: something else\n"))

    def test_not_under_a_running_unit(self) -> None:
        import fcntl

        from nbtsim.init_cmd import run_init
        from nbtsim.targets import get_target

        with tempfile.TemporaryDirectory() as root:
            run = os.path.join(root, "evo", "runs", "sweep")
            os.makedirs(run)
            with open(os.path.join(run, "lock"), "w", encoding="utf-8") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaisesRegex(RuntimeError, "profile sweep"):
                    run_init(get_target("evo"), cache_root=root)
            self.assertEqual(os.listdir(os.path.join(root, "evo")), ["runs"])

    def test_the_folder_asked_for(self) -> None:
        from unittest import mock

        from nbtsim import cli

        for env, root in (({"NBT_SIM_CACHE": "/elsewhere"}, "/elsewhere"), ({"NBT_SIM_CACHE": ""}, cli.paths.FULL_CACHE_ROOT)):
            with mock.patch.dict(os.environ, env), mock.patch.object(cli, "run_init", return_value=root) as init:
                cli.main(["--target", "evo", "init", "--skip-qcow2"])
                self.assertEqual(init.call_args.kwargs["cache_root"], root)


class TestReleases(unittest.TestCase):
    def test_each_unit_has_its_own(self) -> None:
        from nbtsim import manager

        with tempfile.TemporaryDirectory() as folder:
            for name in ("0.9.0", "0.53.1", "0.53.1-x86", "0.54.0-x86", "0.60.0-entrynav2"):
                open(os.path.join(folder, f"nbt-manager-{name}.nbtr"), "wb").close()
            kept, manager.RELEASES = manager.RELEASES, folder
            try:
                found = {t: os.path.basename(manager.newest_release(t) or "") for t in ("evo", "nbt", "entrynav2")}
            finally:
                manager.RELEASES = kept
        self.assertEqual(found, {"evo": "nbt-manager-0.53.1.nbtr", "nbt": "nbt-manager-0.54.0-x86.nbtr",
                                 "entrynav2": "nbt-manager-0.60.0-entrynav2.nbtr"})


class TestRecord(unittest.TestCase):
    """release-check --record: only a full check of exactly what the manager will be released from."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        for name in ("sdk", "manager"):
            os.makedirs(os.path.join(self.root, name, "tools"))
            self.git(name, "init", "-q", "-b", "main")
        self.write("sdk/file", "sdk")
        self.commit("sdk")
        head = self.git("sdk", "rev-parse", "HEAD")
        self.write("manager/sdk.ref", head + "\n")
        self.write("manager/tools/simulator_check.py", "print('digest-of-head')\n")
        self.commit("manager")

    def git(self, name, *args):
        return subprocess.run(["git", "-C", os.path.join(self.root, name), "-c", "user.name=t", "-c",
                               "user.email=t@example.org", "-c", "commit.gpgsign=false", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def write(self, name, text):
        with open(os.path.join(self.root, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def commit(self, name):
        self.git(name, "add", "-A")
        self.git(name, "commit", "-q", "-m", "change")

    def ask(self, targets=("evo", "nbt", "entrynav2"), **changed):
        from nbtsim.release_check import recordable
        given = dict(manager=os.path.join(self.root, "manager"), version=None, evo_release=None, nbt_release=None,
                     entrynav2_release=None, no_apps=False, only="")
        return recordable(argparse.Namespace(**dict(given, **changed)), list(targets))

    def test_only_a_full_check_of_the_committed_sources(self):
        self.assertEqual(self.ask(), "digest-of-head")
        for changed in (dict(version="0.56.0"), dict(no_apps=True), dict(only="doom"), dict(targets=("evo", "nbt"))):
            with self.assertRaises(SystemExit, msg=str(changed)):
                self.ask(**changed)

    def test_an_uncommitted_change_or_another_sdk_is_refused(self):
        self.write("manager/sdk.ref", "0" * 40)
        with self.assertRaisesRegex(SystemExit, "committed"):
            self.ask()
        self.commit("manager")
        with self.assertRaisesRegex(SystemExit, "sdk.ref"):
            self.ask()


class TestRecordNamesTheSimulator(unittest.TestCase):
    """The record says which simulator checked, and which steps passed only when done again."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.origin, self.root = os.path.join(folder.name, "origin"), os.path.join(folder.name, "simulator")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        subprocess.run(["git", "clone", "-q", self.origin, self.root], check=True, capture_output=True)
        os.makedirs(os.path.join(self.root, "host", "nbtsim"))
        self.write("{}")
        self.git("push", "-q", "origin", "HEAD:main")

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@example.org", "-c",
                               "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()

    def write(self, text, commit=True):
        with open(os.path.join(self.root, "host", "nbtsim", "known-problems.json"), "w", encoding="utf-8") as fh:
            fh.write(text)
        if commit:
            self.git("add", "-A")
            self.git("commit", "-q", "-m", "change")

    def test_its_commit_and_known_problems(self):
        from nbtsim.release_check import simulator
        self.assertEqual(simulator(self.root, True), (self.git("rev-parse", "HEAD"), hashlib.sha256(b"{}").hexdigest()))

    def test_one_that_is_changed_or_not_pushed_records_nothing(self):
        from nbtsim.release_check import simulator
        self.write('{"doom": "anything"}', commit=False)
        with self.assertRaisesRegex(SystemExit, "committed"):
            simulator(self.root, True)
        self.assertEqual(simulator(self.root, False)[1], hashlib.sha256(b'{"doom": "anything"}').hexdigest())
        self.git("commit", "-qam", "more known problems")
        with self.assertRaisesRegex(SystemExit, "origin/main"):
            simulator(self.root, True)
        self.git("push", "-q", "origin", "HEAD:main")
        self.assertEqual(simulator(self.root, True)[0], self.git("rev-parse", "HEAD"))

    def test_a_step_done_again_is_told_with_its_first_failure(self):
        from nbtsim.release_check import first_failures
        with tempfile.TemporaryDirectory() as out:
            for name, text in (("evo-gate", "summary: fine\n"), ("evo-update", "noise\nFAIL: the phone | was gone\n"),
                               ("evo-update-again1", "ok\n"), ("evo-update-again2", "ok\n"), ("evo-update-again3", "ok\n"),
                               ("nbt-gate", "FAIL: no\n"), ("nbt-gate-again1", "FAIL: no\n")):
                with open(os.path.join(out, name + ".log"), "w", encoding="utf-8") as fh:
                    fh.write(text)

            def log(name):
                return os.path.join(out, name + ".log")

            found = first_failures(out, [("evo-gate", True, 1.0, log("evo-gate")),
                                         ("evo-update", True, 3.0, log("evo-update-again3")),
                                         ("nbt-gate", False, 1.0, log("nbt-gate-again1"))])
        self.assertEqual(found, ["- Again: evo-update: 4 runs, at first: FAIL: the phone / was gone"])


class TestReleaseCheck(unittest.TestCase):
    def test_parser(self) -> None:
        args = build_parser().parse_args(["release-check", "--version", "0.51.1", "--targets", "nbt", "--no-apps"])
        self.assertEqual((args.subcmd, args.version, args.targets, args.no_apps), ("release-check", "0.51.1", "nbt", True))
        self.assertTrue(args.manager.endswith(os.sep + "manager"))

    def test_self_test_report(self) -> None:
        from nbtsim import selftest
        phone = FakePhone(b"SELFTEST1\t1766400000\t0.51.1\nmanager.release\tp\tverified 0.51.1\n"
                          b"native.diag\ts\tno gateway\nmodule.screen\tf\t0 fps\nunit.firmware\ts\tunknown\n")
        stamp, version, rows = selftest.last_report(phone)  # type: ignore[arg-type]
        self.assertEqual((stamp, version, len(rows)), (1766400000, "0.51.1", 4))
        self.assertEqual(rows[2], ("module.screen", "f", "0 fps"))
        problems = selftest.judge(rows)
        self.assertEqual(problems, ["module.screen FAIL: 0 fps", "unit.firmware skip: unknown"])
        self.assertIn("no engine computer", selftest.markdown(rows, version))
        self.assertEqual(selftest.last_report(FakePhone(b"SELFTEST1\tnone\n"))[0], 0)  # type: ignore[arg-type]
        self.assertEqual(selftest.judge([]), ["manager.release missing from the report"])

    def test_the_finger_only_when_the_module_waits_for_it(self) -> None:
        from nbtsim.selftest import touch_for
        page = "COMPANION\tready\ntitle\tSelf test\nprogress\tProgress\t{}\n"
        taken, back = "1.0 gui[7] touch: taken for the shown application\n", "2.0 gui[7] touch: back with iDrive\n"
        self.assertEqual(touch_for(page.format(50), lambda: taken), [720, 270])
        self.assertEqual(len(touch_for(page.format(66), lambda: back + taken)), 4)
        for percent, log in ((33, taken), (83, taken), (100, taken), (50, ""), (50, taken + back),
                             (50, "1.0 gui[7] touch: taken while the manager is shown\n")):
            self.assertEqual(touch_for(page.format(percent), lambda: log), [], (percent, log))
        self.assertEqual(touch_for("", lambda: taken), [])

    def test_a_wrong_build_setting_shows_before_anything_starts(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            out = os.path.join(folder, "out")
            base = {k: v for k, v in os.environ.items() if k != "NBT_TOOLCHAIN"}
            for extra, said in (({}, "set NBT_TOOLCHAIN"),
                                ({"NBT_TOOLCHAIN": folder + "/gone"}, "NBT_TOOLCHAIN names " + folder + "/gone")):
                run = subprocess.run([os.path.join(ROOT, "bin", "nbt-sim"), "release-check", "--targets", "entrynav2",
                                      "--out", out], env=dict(base, **extra), text=True,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn(said, run.stdout)
                self.assertFalse(os.path.exists(out))

    def test_its_temporary_files_are_not_in_tmp(self) -> None:
        from nbtsim import paths, release_check
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(paths, "CACHE_ROOT", os.path.join(folder, "cache")):
            os.mkdir(os.path.join(folder, "simulator"))
            said = [sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())"]
            _, passed, _, log = release_check.step("temporary", said, dict(os.environ), folder)
            self.assertTrue(passed)
            with open(log, encoding="utf-8") as fh:
                self.assertEqual(fh.read().strip(), os.path.join(folder, "cache", "tmp"))

    def test_what_a_step_left_out_is_no_pass_to_record(self) -> None:
        """With --record a skipped check has failed (1 Jan 2027: one could be recorded as passed)."""
        from nbtsim import paths, release_check
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(paths, "CACHE_ROOT", os.path.join(folder, "cache")):
            os.mkdir(os.path.join(folder, "simulator"))
            for text, out in (("ok 1\nsummary: SKIPPED, a release from before the guard", True),
                              ("SKIPPED: this image has no iDrive", True), ("SKIP: no Evo release at x", True),
                              ("  not checked: 0.59.0 takes no patches", True), ("NOT CHECKED: welcome: x", True),
                              ("ALL PASSED; not checked: its picture", True),
                              ("self test: 42 passed, 1 failed, 5 skipped", False), ("ok: the skipped line is there", False)):
                said = [sys.executable, "-c", f"print({text!r})"]
                for strict in (False, True):
                    row = release_check.step("left-out", said, dict(os.environ), folder, strict)
                    self.assertEqual(row[1], not (strict and out), text)
                    self.assertEqual(release_check.passed_before(row, strict), row[1])
                self.assertEqual(release_check.passed_before((*row[:1], True, *row[2:]), True), not out, text)
                self.assertEqual(release_check.again("left-out", said, dict(os.environ), folder, True)[1], not out, text)

    def test_a_sweep_says_which_check_did_not_look(self) -> None:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import app_sweep
        said = dict.fromkeys(app_sweep.CHECKS, "")
        for target, missing in (("evo", ["finger", "number keys", "interruptions", "languages", "stall", "slow disk",
                                          "welcome"]),
                                ("nbt", ["left aside", "interruptions", "languages", "stall", "slow disk"]),
                                ("entrynav2", ["left aside", "interruptions", "languages"])):
            self.assertEqual(app_sweep.not_checked(said, target), missing)
        self.assertEqual(app_sweep.not_checked({"welcome": "welcome: OK", "finger": ""}, "evo"), ["finger"])
        self.assertEqual(app_sweep.not_checked({}, "evo"), [])

    def test_the_two_parts_of_a_sweep_leave_nothing_out(self) -> None:
        from nbtsim import release_check
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import app_sweep

        def asked(words: list[str], name: str, otherwise: str) -> set[str]:
            said = words[words.index(name) + 1] if name in words else otherwise
            return {w for w in said.split(",") if w}
        self.assertEqual(set(release_check.AFTER), set(release_check.APPS))
        for target, after in release_check.AFTER.items():
            apps = release_check.APPS[target]
            self.assertLessEqual(asked(apps, "--without", ""), asked(after, "--only", ""))
            self.assertNotIn("--only", apps)
            every = ",".join(app_sweep.CHECKS)
            self.assertEqual(asked(apps, "--checks", every) | asked(after, "--checks", every), set(app_sweep.CHECKS))
            self.assertIn("gauges", asked(after, "--only", ""))

    def test_what_failed_has_to_pass_several_times(self) -> None:
        """--again: one pass after a failure says little (a fault seen in one run of two, 25 Dec 2026)."""
        from nbtsim import release_check
        for name, answers, passes, runs in (("nbt-update", [1, 1, 1], True, 3), ("nbt-update", [1, 0], False, 2),
                                            ("evo-sweep", [1, 1], True, 2), ("evo-sweep", [0], False, 1)):
            with tempfile.TemporaryDirectory() as out:
                given = iter(answers)
                step = mock.Mock(side_effect=lambda n, *_: (n, bool(next(given)), 1.0, os.path.join(out, n + ".log")))
                with mock.patch.object(release_check, "step", step):
                    found = release_check.again(name, [], {}, out)
                self.assertEqual(found[:3], (name, passes, float(runs)))
                self.assertEqual([c.args[0] for c in step.call_args_list], [f"{name}-again{n + 1}" for n in range(runs)])

    def test_again_only_with_what_was_checked(self) -> None:
        from nbtsim import release_check
        with tempfile.TemporaryDirectory() as out:
            release = os.path.join(out, "manager.nbtr")
            with open(release, "w", encoding="utf-8") as fh:
                fh.write("one")
            with self.assertRaisesRegex(SystemExit, "no finished check"):
                release_check.earlier(out)
            os.mkdir(os.path.join(out, "simulator"))
            args = mock.Mock(targets="evo", only="", no_apps=False, seconds=15.0, evo_cache="/x")
            release_check.keep(out, args, {"evo": release}, "abc", [("evo-gate", True, 1.0, "a"), ("evo-sweep", False, 1.0, "b")])
            found = release_check.earlier(out)
            self.assertEqual((found["sources"], found["asked"]["targets"], found["steps"][1][1]), ("abc", "evo", False))
            with open(release, "a", encoding="utf-8") as fh:
                fh.write("two")
            with self.assertRaisesRegex(SystemExit, "not the release that was checked"):
                release_check.earlier(out)
            with open(release, "w", encoding="utf-8") as fh:
                fh.write("one")
            release_check.keep(out, args, {"evo": release}, "abc", [("evo-gate", True, 1.0, "a")])
            with self.assertRaisesRegex(SystemExit, "passed"):
                release_check.earlier(out)

    def test_an_old_image_is_refused(self) -> None:
        from nbtsim import paths, release_check
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(SystemExit, "image of NBT .*init --target nbt"):
                release_check.old_image("nbt", folder)
            paths.stamp_image(folder)
            release_check.old_image("nbt", folder)

    def test_it_runs_from_a_copy_of_the_checks(self) -> None:
        from nbtsim import paths
        from nbtsim.release_check import frozen
        with tempfile.TemporaryDirectory() as out:
            copy = frozen(out)
            known = os.path.join("host", "nbtsim", "known-problems.json")
            self.assertFalse(os.path.samefile(os.path.join(copy, known), os.path.join(paths.ROOT, known)))
            self.assertTrue(os.path.samefile(os.path.join(copy, "README.md"), os.path.join(paths.ROOT, "README.md")))
            there = subprocess.run([sys.executable, "-c", "from nbtsim import paths; print(paths.ROOT)"], text=True,
                                   env=dict(os.environ, PYTHONPATH=os.path.join(copy, "host")), stdout=subprocess.PIPE)
            self.assertEqual(there.stdout.strip(), copy)

    def test_what_is_left_aside_can_be_ended_with_back(self) -> None:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import app_sweep
        row = {"running": True, "stopped": "BACK", "broke_off": False}
        self.assertTrue(app_sweep.leaves(row))
        for other in ({"stopped": ""}, {"running": False}, {"broke_off": True}):  # "": as Android Auto
            self.assertFalse(app_sweep.leaves({**row, **other}))

        def breaks() -> str:
            raise ValueError("no such thing")

        self.assertIn("finger: FAILED, the check broke off: ValueError", app_sweep.one_line("finger", breaks))

    def test_a_manager_that_ended_by_itself_fails_the_sweep(self) -> None:
        # The log of a check of 24 Dec 2026 that passed (0.56.0, NBT EVO).
        from nbtsim.manager_end import Watch, ends
        log = ["700.100 launcher[28528664] GUI ready after 100 ms\n780.000 gui[28626972] screen apps -> settings\n",
               "785.121 gui[28626972] worker channel lost; closing so the launcher restarts both\n"
               "785.158 gui[28626972] exit (worker channel lost), status 1\n"
               "785.211 launcher[28528664] worker exited with status 1\n"
               "785.257 launcher[28528664] crash report manager: 1 in slot 0 (manager GUI exited with status 1)\n"
               "785.281 launcher[28528664] manager GUI exited with status 1; restart in 500 ms\n",
               "790.000 launcher[28528664] GUI ready after 101 ms\n799.0 worker[9] worker terminated by signal 15\n"]
        self.assertEqual(ends(log[0] + log[2]), [])
        self.assertIn("launcher crash report manager: 1 in slot 0 (manager GUI exited with status 1)", ends(log[1]))
        for line in ("1.0 launcher[2] manager GUI heartbeat or lease lost; restart in 500 ms",
                     "1.0 launcher[2] manager GUI not ready within 5 s; restart in 500 ms",
                     "1.0 gui[3] car screen: swap did not return within 2000 ms; the GUI ends"):
            self.assertEqual(len(ends(line)), 1, line)
        steps = iter(log)
        watch = Watch(lambda: "", lambda end: next(steps))
        watch.start()
        watch.after("gauges")
        self.assertIn("manager: OK", watch.verdict())
        watch.after("doom")
        watch.after("stall")
        self.assertIn("manager: FAILED, it ended by itself (doom: gui worker channel lost", watch.verdict())
        self.assertNotIn("stall", watch.verdict())
        listed = Watch(lambda: "", lambda end: log[1])
        listed.after("slow disk", known=True)
        self.assertEqual(listed.found, [])

    def test_an_application_in_black_or_with_crashes_or_that_stays_fails_the_sweep(self) -> None:
        from nbtsim import known
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import app_sweep
        good = {"package": "doom-1.6.0.nbt", "app": "doom", "installed": True, "started": True, "running": True,
                "picture": True, "crashes": 0, "sound": 0, "unheard": 0, "source_back": None, "low": 0.3,
                "stopped": "BACK", "broke_off": False, "other_unit": False}
        self.assertEqual(known.problems(good), [])
        for other, problem in (({"picture": False}, known.BLACK), ({"crashes": 3}, known.CRASHED),
                               ({"stopped": ""}, known.STAYS)):
            self.assertEqual(known.problems({**good, **other}), [problem])
            self.assertFalse(app_sweep.apps_summary([{**good, **other}], "evo")[0])
        self.assertEqual(known.problems({**good, "app": "android-auto", "stopped": ""}), [])
        # A starved unit gives BACK on too late to tell, and fails for that.
        self.assertEqual(known.problems({**good, "low": None, "stopped": ""}), ["starves the unit"])
        self.assertEqual(known.problems({**good, "running": False, "picture": False, "stopped": ""}), ["ended by itself"])

    def test_which_application_takes_the_touch_screen(self) -> None:
        import struct
        from nbtsim.finger import takes_touch
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.nbt")
            for fields, takes in (("id=a\nbridge-optional=status,touch,companion\n", True), ("bridge=touch\n", True),
                                  ("id=a\n", False), ("bridge=status\ntext=touch\n", False)):
                with open(path, "wb") as fh:
                    fh.write(b"NBTMGR2\n" + struct.pack(">II", len(fields), 0) + fields.encode())
                self.assertIs(takes_touch(path), takes, fields)

    def test_a_number_key_reaches_idrive_only_over_an_application_that_leaves_it(self) -> None:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import types
        from unittest import mock
        import app_sweep
        from nbtsim import number_keys
        self.assertEqual(number_keys.key_bytes(3, 2), "set 15 0c c02 00 00 02 00 00 00 00 00")
        self.assertRegex("onFuncBMB changed: 0 touched, 3 pressed", number_keys.PRESSED)
        self.assertNotRegex("onFuncBMB changed: 3 touched", number_keys.PRESSED)

        quiet = {name: mock.Mock(return_value=True) for name in ("open_app", "leave_app", "running", "gui_live")}
        sup = types.SimpleNamespace(target=types.SimpleNamespace(id="evo"))
        row = {"running": True, "stopped": "with BACK"}
        rows = [{**row, "app": "doom", "number_keys": False}, {**row, "app": "gauges", "number_keys": True}]
        with mock.patch.multiple(number_keys.drive, **quiet), mock.patch.object(number_keys.time, "sleep"), \
                mock.patch.object(app_sweep, "end_app") as ended:
            for reached, said in (([False, True], "number keys: OK, kept from iDrive with doom, left to iDrive by gauges"),
                                  ([True], "number keys: FAILED, iDrive gets a number key behind doom"),
                                  ([False, False], "number keys: FAILED, iDrive does not get a number key that gauges leaves to it")):
                with mock.patch.object(number_keys, "reaches_idrive", side_effect=reached):
                    self.assertEqual(app_sweep.number_key(sup, None, rows, 0), said)  # type: ignore[arg-type]
            self.assertEqual(ended.call_count, 2)
            pressed = "onFuncBMB changed: 0 touched, 3 pressed"
            for before, after, log, reached in (("a", "a" + pressed, number_keys.SHIM, True), ("a", "ab", number_keys.SHIM, False),
                                                (pressed, pressed + "b", number_keys.SHIM, False), ("", "", number_keys.SHIM, None),
                                                ("a", "ab", "", None)):
                with mock.patch.object(number_keys, "ctl"), mock.patch.object(number_keys.drive, "log_end"), \
                        mock.patch.object(number_keys.drive, "log_since", return_value=log), \
                        mock.patch.object(number_keys, "ssh_rc", side_effect=[(0, before, ""), (0, after, "")]):
                    if reached is None:  # nothing was read, or no key seen: no result, never a pass
                        self.assertRaises(RuntimeError, number_keys.reaches_idrive, sup)
                    else:
                        self.assertIs(number_keys.reaches_idrive(sup), reached)
            sup.target.id = "nbt"
            self.assertEqual(app_sweep.number_key(sup, None, rows, 0), "")  # type: ignore[arg-type]

    def test_android_auto_over_the_welcome_screen(self) -> None:
        import types
        import app_sweep
        from nbtsim import welcome

        class Unit:
            """iDrive (its screen, its cursor) and the manager's answers, with one thing wrong."""

            def __init__(self, wrong: str = "") -> None:
                self.wrong, self.screen, self.at, self.said, self.log = wrong, 3, 0, "1 aside", ""
                self.looks = self.releases = 0

            def ctl(self, _sup: object, step: str) -> None:
                held = self.said.endswith("held")
                if step in (welcome.SWITCHED_ON, welcome.AWAKE):
                    self.screen = welcome.WELCOME if step == welcome.SWITCHED_ON else 3
                    if held and self.wrong == "dropped" and step == welcome.AWAKE:
                        self.said = "3 aside"
                elif step == "key option":
                    self.screen = 3 if self.wrong == "no panel" else welcome.OPTIONS
                elif step == "key menu" and held and self.wrong != "menu":
                    self.said = "3 aside"
                elif step.startswith("turn") and (not held or self.wrong == "knob"):
                    self.at += 1

            def ssh_rc(self, _sup: object, command: str, stdin_data: bytes = b"") -> tuple[int, str, str]:
                if command.startswith("cat >"):
                    if stdin_data.endswith(b" release\n"):
                        self.releases += 1
                        if self.releases == 2:
                            self.screen = welcome.EMPTY if self.wrong == "left over" else 3
                        self.log += welcome.POPUP if self.wrong == "popup left" else ""
                        self.said = "4 aside"
                    elif self.screen == welcome.OPTIONS and self.wrong != "panel refused":
                        self.said, self.log = "2 held", "" if self.wrong == "at once" else welcome.POPUP
                        if self.wrong == "over it":
                            self.log += welcome.OVER
                        else:
                            self.screen = 50008
                    elif self.screen != welcome.OPTIONS and self.wrong != "refused":
                        self.said = "2 held"
                        self.log = welcome.OVER + ("" if self.wrong == "touch" else welcome.TOUCH)
                    return 0, "", ""
                if self.wrong == "panel lost" and self.screen == 50008:
                    self.looks += 1
                    return 0, "2 held\n" if self.looks < 3 else "3 aside\n", ""
                return 0, self.said + "\n", ""

        for wrong, said in (("", ""), ("panel lost", "handed it over"), ("left over", "stays on an empty screen"), ("no panel", "does not show its options"), ("panel refused", "options panel and is told"),
                            ("over it", "did not hand it"), ("at once", "nothing was tried"), ("popup left", "came up again"), ("refused", "gets no answer"), ("touch", "without the touch"), ("dropped", "lost the screen"),
                            ("knob", "moved iDrive"), ("menu", "MENU does not lead")):
            unit = Unit(wrong)
            with mock.patch.object(welcome, "ctl", unit.ctl), mock.patch.object(welcome, "ssh_rc", unit.ssh_rc), \
                    mock.patch.object(welcome, "wait_for", lambda ready, *times: ready()), mock.patch.object(welcome.time, "sleep"), \
                    mock.patch.multiple(welcome.drive, running=lambda *a: True, gui_live=lambda *a: False, log_end=lambda *a: "",
                                        state=lambda sup: unit.screen, context=lambda sup: (unit.screen, unit.at, 1),
                                        log_since=lambda sup, end: unit.log):
                found = welcome.check(mock.Mock(), "android-auto")
            self.assertTrue(said in found if said else not found, (wrong, found))

        sup = types.SimpleNamespace(target=types.SimpleNamespace(id="evo"))
        rows = [{"app": "doom", "running": True}, {"app": welcome.HOLDS, "running": True}]
        with mock.patch.object(app_sweep, "end_app") as ended:
            for wrong, said in (("", "welcome: OK"), ("no answer", "welcome: FAILED, no answer")):
                with mock.patch.object(welcome, "check", return_value=wrong):
                    self.assertTrue(app_sweep.back_in_the_car(sup, None, rows, 0).startswith(said))  # type: ignore[arg-type]
            self.assertEqual(ended.call_count, 2)
            self.assertIn("FAILED", app_sweep.back_in_the_car(sup, None, [{"app": welcome.HOLDS, "running": False}], 0))  # type: ignore[arg-type]
            self.assertEqual(app_sweep.back_in_the_car(sup, None, rows[:1], 0), "")  # type: ignore[arg-type]
            sup.target.id = "nbt"
            self.assertEqual(app_sweep.back_in_the_car(sup, None, rows, 0), "")  # type: ignore[arg-type]

    def test_the_shortcut_stays_until_the_application_runs(self) -> None:
        """A press that the manager handles only as it opens (its door job had the lock) finds its application."""
        from unittest import mock
        from nbtsim import drive
        unit = {"shortcuts": "gauges\n", "app": ""}

        def ssh_rc(_sup, command: str, stdin_data: bytes = b"", **_kw):  # type: ignore[no-untyped-def]
            if f"cat > {drive.SHORTCUTS}" in command:
                unit["shortcuts"] = stdin_data.decode()
            return 0, unit["shortcuts"] if command.startswith(f"cat {drive.SHORTCUTS}") else "", ""

        def open_manager(_sup, before_press) -> None:  # type: ignore[no-untyped-def]
            before_press()
            unit["app"] = unit["shortcuts"].split()[0]

        with mock.patch.multiple(drive, ssh_rc=ssh_rc, open_manager=open_manager, installed=lambda sup: ["doom"], gui_live=lambda sup: False,
                                 running=lambda sup, app: unit["app"] == app, wait_for=lambda ready, *times: ready()):
            drive.open_app(None, "doom")  # type: ignore[arg-type]
        self.assertEqual(unit, {"shortcuts": "gauges\n", "app": "doom"})

    def test_the_managers_log_read_across_a_new_one(self) -> None:
        from unittest import mock
        from nbtsim import drive
        files = {"debug.log.1": "", "debug.log": "1.0 a\n2.0 b\n"}

        def ssh_rc(_sup, command: str, **_kw):  # type: ignore[no-untyped-def]
            return 0, "".join(files[name.rsplit("/", 1)[1]] for name in command.split() if "debug.log" in name), ""

        with mock.patch.object(drive, "ssh_rc", ssh_rc):
            end = drive.log_end(None)  # type: ignore[arg-type]
            self.assertEqual(end, "2.0 b")
            self.assertEqual(drive.log_since(None, end).split(), [])  # type: ignore[arg-type]
            files["debug.log"] += "3.0 c\n"
            self.assertEqual(drive.log_since(None, end).split(), ["3.0", "c"])  # type: ignore[arg-type]
            files.update({"debug.log.1": files["debug.log"], "debug.log": "4.0 d\n"})  # a new one begun
            self.assertEqual(drive.log_since(None, end).split(), ["3.0", "c", "4.0", "d"])  # type: ignore[arg-type]
            files.update({"debug.log.1": "8.0 x\n", "debug.log": "9.0 y\n"})  # the line long gone
            self.assertEqual(drive.log_since(None, end).split(), ["8.0", "x", "9.0", "y"])  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
