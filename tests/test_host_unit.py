# SPDX-License-Identifier: MPL-2.0
"""Pure host unit tests for NBTFoundry multi-target simulator."""
from __future__ import annotations

import os
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "host"))

from nbtsim.cli import build_parser  # noqa: E402
from nbtsim.gpu import DEFAULT_GPU_BIN, GpuDaemon  # noqa: E402
from nbtsim import multiboot, paths, setup_cmd  # noqa: E402
from nbtsim.qcow2 import boot_args, build_opt_tar, machine_args  # noqa: E402
from nbtsim.qemu import build_qemu_cmd  # noqa: E402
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
            self.assertIn("restrict=on,hostfwd=tcp:127.0.0.1:8223-172.16.222.1:8080", cmd)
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
            finally:
                daemon.stop()
            self.assertFalse(os.path.exists(sock))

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
            old = os.environ.get("XDG_DATA_HOME")
            os.environ["XDG_DATA_HOME"] = td
            try:
                self.assertEqual(cmd_install_desktop(build_parser().parse_args(["install-desktop"])), 0)
            finally:
                if old is None:
                    del os.environ["XDG_DATA_HOME"]
                else:
                    os.environ["XDG_DATA_HOME"] = old
            evo = open(os.path.join(td, "applications", "nbtfoundry-simulator-evo.desktop")).read()
            self.assertIn("Name=NBT EVO simulator", evo)
            self.assertIn(os.path.join(ROOT, "bin", "nbt-sim") + " app --target evo --log ", evo)
            self.assertTrue(os.path.exists(os.path.join(td, "applications", "nbtfoundry-simulator-nbt.desktop")))
            self.assertTrue(os.path.exists(os.path.join(td, "icons", "hicolor", "scalable", "apps",
                                                        "nbtfoundry-simulator.svg")))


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
                target=SimpleNamespace(default_ssh_host="127.0.0.1"), phone_port=server.getsockname()[1])
            phone._port = PORTS - 2  # over the end of the range and on from its start
            seen = []
            for _ in range(4):
                conn = phone._connect(5.0)
                seen.append(conn.sock.getsockname()[1])
                conn.close()
            self.assertEqual(len(set(seen)), 4)
            self.assertTrue(all(FIRST_PORT <= port < FIRST_PORT + PORTS for port in seen))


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

    def test_every_package_has_a_name_for_each_system(self) -> None:
        for rows in setup_cmd.PACKAGES.values():
            for row in rows:
                self.assertEqual(len(row), 4, row)
                self.assertTrue(all(row), row)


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

    def test_the_list(self) -> None:
        from nbtsim import known

        self.assertTrue(known.load())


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


if __name__ == "__main__":
    unittest.main()
