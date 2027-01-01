# SPDX-License-Identifier: MPL-2.0
"""QEMU process supervisor with QMP control, serial log watcher, and appreset handling."""
from __future__ import annotations

import fcntl
import os
import select
import shutil
import signal
import socket
import subprocess
import threading
import time
from typing import Optional

from . import entrynav2, paths
from .gpu import GpuDaemon
from .init_cmd import REPO_ROOT, target_cache_dir
from .qcow2 import boot_args, create_cow_overlay, machine_args
from .qmp import QmpClient, QmpError
from .snapshot import Snapshots
from .targets.base import TargetSpec

APPRESET_SENTINEL = b"@@NBT-SIM-APPRESET@@"
BOOT_READY_SENTINEL = b"@@NBT-SIM-BOOT-READY@@"


def _run_dir(cache_dir: str, profile: str) -> str:
    return os.path.join(cache_dir, "runs", profile)


def build_qemu_cmd(
    target: TargetSpec,
    cache_dir: str,
    run_dir: str,
    uboot_bin: str,
    ssh_port: int,
    overlay_qcow2: str,
    autostart_ssh: bool = True,
    audiodev: str = "none",
    phone_port: int = 0,
) -> list[str]:
    fat_dir = os.path.join(run_dir, "fat")
    os.makedirs(fat_dir, exist_ok=True)
    ifs_src = os.path.join(cache_dir, "fat", "ifs.bin") if autostart_ssh else os.path.join(cache_dir, "ifs-no-ssh.bin")
    shutil.copy2(ifs_src, os.path.join(fat_dir, "ifs.bin"))

    shm_path = os.path.join(run_dir, "ivshmem.bin")
    if not os.path.exists(shm_path):
        with open(shm_path, "wb") as f:
            f.truncate(target.ivshmem_size_mb * 1024 * 1024)

    qmp_sock = os.path.join(run_dir, "qmp.sock")
    cmd = machine_args(target) + boot_args(
        target, uboot_bin, os.path.join(cache_dir, "uboot-env.bin"), fat_dir, os.path.join(fat_dir, "ifs.bin")
    )
    cmd += [
        "-device",
        f"e1000,netdev=net0,addr={target.pci_addrs['e1000']}",
        "-netdev",
        f"user,id=net0,hostfwd=tcp:{target.default_ssh_host}:{ssh_port}-:22",
        "-object",
        f"memory-backend-file,id=shmmem,mem-path={shm_path},size={target.ivshmem_size_mb}M,share=on",
        "-device",
        f"ivshmem-plain,memdev=shmmem,master=on,addr={target.pci_addrs['ivshmem']}",
        "-device",
        f"usb-ehci,id=ehci,addr={target.pci_addrs['usb_ehci']}",
        "-drive",
        f"file={overlay_qcow2},format=qcow2,if=none,id=sda0",
        "-device",
        "usb-storage,bus=ehci.0,drive=sda0",
        "-display",
        "none",
        "-serial",
        "stdio",
        "-qmp",
        f"unix:{qmp_sock},server=on,wait=off",
    ]
    if target.phone_ip and phone_port:
        net = target.phone_ip.rsplit(".", 1)[0]
        cmd += [
            "-device",
            f"e1000,netdev=wifi,addr={target.pci_addrs['wifi']}",
            "-netdev",
            f"user,id=wifi,net={net}.0/24,host={net}.2,dhcpstart={net}.10,restrict=on,"
            f"{target.phone_forwards(phone_port)}",
        ]
    if target.qemu_sound:
        cmd += ["-audiodev", f"{audiodev},id=snd0", "-device", f"{target.qemu_sound},audiodev=snd0"]
    cmd += target.extra_qemu_args
    return cmd


def qemu_audiodev(run_dir: str, headless: bool) -> str:
    """QEMU's audio back end for a target with a sound card (TargetSpec.qemu_sound).

    As the compositor's ring: played in a window, kept headless (here in
    <run_dir>/sound.wav, for the gates); NBT_SIM_AUDIO=on|off overrides, NBT_SIM_AUDIODEV
    names QEMU's back end outright (e.g. "alsa").
    """
    forced = os.environ.get("NBT_SIM_AUDIODEV", "")
    if forced:
        return forced
    audio = os.environ.get("NBT_SIM_AUDIO", "")
    if audio == "off":
        return "none"
    if headless and audio != "on":
        return f"wav,path={os.path.join(run_dir, 'sound.wav')}"
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    if runtime and os.path.exists(os.path.join(runtime, "pipewire-0")):
        return "pipewire"
    if runtime and os.path.exists(os.path.join(runtime, "pulse", "native")):
        return "pa"
    return "sdl"


class AlreadyRunning(RuntimeError):
    """The unit (this profile of it) runs in another process."""


def locked(path: str) -> bool:
    """Whether a process holds the lock file."""
    try:
        with open(path, encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


class SimSupervisor:
    """In-process QEMU supervisor used by tests and `nbt-sim up`."""

    def __init__(
        self,
        target: TargetSpec,
        profile: str = "stock",
        cache_root: Optional[str] = None,
        ssh_port: Optional[int] = None,
        autostart_ssh: bool = True,
        fresh_overlay: bool = False,
        enable_gpu: bool = True,
        headless_gpu: bool = True,
        window_title: str = "",
        snapshot: str = "",
    ) -> None:
        self.target = target
        self.snapshot = snapshot  # start() goes on from it, instead of booting the unit
        self.profile = profile
        self.cache_dir = target_cache_dir(target, cache_root or paths.image_root(target.id))
        self.run_dir = _run_dir(self.cache_dir, profile)
        self.ssh_port = ssh_port or target.default_ssh_port
        # The phone's way in (the manager's port 8080 on the unit's Wi-Fi), beside SSH's.
        self.phone_port = self.ssh_port + 6000 if target.phone_ip else 0
        self.autostart_ssh = autostart_ssh
        self.fresh_overlay = fresh_overlay
        self.enable_gpu = enable_gpu
        self.headless_gpu = headless_gpu
        self.window_title = window_title
        self.qmp_sock = os.path.join(self.run_dir, "qmp.sock")
        self.gpu_sock = os.path.join(self.run_dir, "gpu.sock")
        self.gpu_log_path = os.path.join(self.run_dir, "gpu.log")
        self.shm_path = os.path.join(self.run_dir, "ivshmem.bin")
        self.serial_log_path = os.path.join(self.run_dir, "serial.log")
        self.overlay_path = os.path.join(self.run_dir, "overlay.qcow2")
        self.gpu: Optional[GpuDaemon] = None
        self.proc: Optional[subprocess.Popen[bytes]] = None
        self.attached_pid = 0  # QEMU's, of a unit another process runs
        self._reader: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()
        self._boot_evt = threading.Event()
        self._boot_count = 0
        self._lock = threading.Lock()
        # A guest that goes silent after a reset, or the x86 one after its start, is reset
        # again (its kernel sometimes stops in its clock set-up, before the boot script).
        self._reset_pending = False
        self._reset_tries = 0
        self._last_output = 0.0
        self._reset_silence = 12.0 if target.use_kvm else 60.0
        self._log_fp = None
        self._lock_fp = None
        self.stopping = False

    @classmethod
    def attached(cls, target: TargetSpec, profile: str, cache_root: Optional[str], state: dict) -> "SimSupervisor":
        """A running unit of another process (its state.json): to drive, not to start or stop."""
        sup = cls(target, profile=profile, cache_root=cache_root, ssh_port=int(state["ssh_port"]),
                  headless_gpu=bool(state.get("headless", True)))
        sup.attached_pid = int(state["pid"])
        if state.get("gpu_sock"):
            sup.gpu = GpuDaemon(shm_path=sup.shm_path, ctrl_sock=state["gpu_sock"], log_path=sup.gpu_log_path)
        return sup

    @property
    def pid(self) -> int:
        """QEMU's."""
        return self.proc.pid if self.proc is not None else self.attached_pid

    def is_running(self) -> bool:
        """Whether some process has this unit (this profile) running."""
        return locked(os.path.join(self.run_dir, "lock"))

    def _take(self) -> None:
        """The profile's folder and the unit's ports, before anything is changed."""
        os.makedirs(self.run_dir, exist_ok=True)
        lock = open(os.path.join(self.run_dir, "lock"), "w", encoding="utf-8")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            raise AlreadyRunning(f"it is already running (profile {self.profile})") from None
        for port in filter(None, (self.ssh_port, self.phone_port, self.phone_port and self.phone_port + 1000)):
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    probe.bind((self.target.default_ssh_host, port))
                except OSError as exc:
                    lock.close()
                    raise RuntimeError(f"port {port} of this PC is taken ({exc.strerror}): by a unit that still runs, "
                                       "or choose another with --ssh-port") from None
        self._lock_fp = lock

    def _last_words(self) -> str:
        """The end of the serial log, where QEMU says why it stopped."""
        time.sleep(0.3)
        lines = [line for line in self.read_serial_log().splitlines() if line.strip()]
        return "\n".join(lines[-4:]) or f"see {self.serial_log_path}"

    def command(self) -> list[str]:
        """QEMU's, for this unit and run."""
        if self.target.os == "linux":
            return entrynav2.qemu_cmd(self.target, self.cache_dir, self.run_dir, self.ssh_port, self.qmp_sock,
                                      self.shm_path, self.phone_port)
        # `nbt-sim init` copies the U-Boot it built into the cache; older caches use the build's.
        uboot_bin = os.path.join(self.cache_dir, "u-boot.bin")
        if not os.path.exists(uboot_bin):
            uboot_bin = os.path.join(REPO_ROOT, "build", self.target.id, "u-boot.bin")
        return build_qemu_cmd(
            target=self.target,
            cache_dir=self.cache_dir,
            run_dir=self.run_dir,
            uboot_bin=uboot_bin,
            ssh_port=self.ssh_port,
            overlay_qcow2=self.overlay_path,
            autostart_ssh=self.autostart_ssh,
            audiodev=qemu_audiodev(self.run_dir, self.headless_gpu or not self.enable_gpu),
            phone_port=self.phone_port,
        )

    def start(self) -> None:
        self._take()
        self.stopping = False
        try:
            self._start()
        except BaseException:
            self.stop()
            raise

    def _start(self) -> None:
        disks = {"base.qcow2": self.overlay_path}
        if self.target.os == "linux":
            disks = {"system.qcow2": self.overlay_path, "data.qcow2": os.path.join(self.run_dir, "data.qcow2")}
        fresh = self.fresh_overlay or not all(os.path.exists(p) for p in disks.values())
        for name, overlay in disks.items():
            base = os.path.join(self.cache_dir, name)
            if not os.path.exists(base):
                raise FileNotFoundError(f"Missing {base}; run `nbt-sim init --target {self.target.id}` first")
            if fresh:
                create_cow_overlay(base, overlay)
        if fresh:
            self.snapshots().forget()

        # Ensure ivshmem backing file exists before starting GPU daemon and QEMU.
        min_shm = self.target.ivshmem_size_mb * 1024 * 1024
        if not os.path.exists(self.shm_path) or os.path.getsize(self.shm_path) < min_shm:
            with open(self.shm_path, "wb") as f:
                f.truncate(min_shm)

        if self.enable_gpu:
            self.gpu = GpuDaemon(
                shm_path=self.shm_path,
                ctrl_sock=self.gpu_sock,
                log_path=self.gpu_log_path,
                headless=self.headless_gpu,
                width=self.target.panel[0],
                height=self.target.panel[1],
                title=self.window_title,
            )
            self.gpu.start()

        if os.path.exists(self.qmp_sock):
            os.unlink(self.qmp_sock)

        cmd = self.command()
        if self.snapshot:
            cmd.append("-S")  # stopped until the snapshot is in its memory
        self._stop_evt.clear()
        self._boot_evt.clear()
        self._log_fp = open(self.serial_log_path, "wb")
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        self._last_output, self._reset_tries = time.monotonic(), 0
        self._reset_pending = self.target.use_kvm and not self.snapshot
        self._reader = threading.Thread(target=self._serial_loop, daemon=True)
        self._reader.start()
        self._wait_qmp(timeout=15.0)
        if self.snapshot:
            self.snapshots().load(self.snapshot)
            with self.qmp() as q:
                q.execute("cont")
            with self._lock:
                self._boot_count += 1

    def _wait_qmp(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if os.path.exists(self.qmp_sock):
                try:
                    with QmpClient(self.qmp_sock, timeout=2.0) as q:
                        q.query_status()
                    return
                except (OSError, QmpError):
                    pass
            if self.proc and self.proc.poll() is not None:
                raise RuntimeError(f"QEMU stopped at once ({self.proc.returncode}): {self._last_words()}")
            time.sleep(0.1)
        raise TimeoutError(f"QMP socket did not come up: {self.qmp_sock}")

    def _serial_loop(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        fd = self.proc.stdout.fileno()
        tail = b""
        while not self._stop_evt.is_set():
            rlist, _, _ = select.select([fd], [], [], 0.25)
            if self.graphics_lost():
                self._note(self.graphics_lost())
                self.proc.kill()  # every command still waiting for the unit ends now
                break
            if not rlist:
                if self.proc.poll() is not None:
                    break
                if (self._reset_pending and self._reset_tries < 3
                        and time.monotonic() - self._last_output > self._reset_silence):
                    self._reset_tries += 1
                    self._note(f"no boot {self._reset_silence:.0f} s after the start or reset: reset again ({self._reset_tries}/3)")
                    self._trigger_qmp_reset()
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            self._last_output = time.monotonic()
            if self._log_fp is not None:
                self._log_fp.write(chunk)
                self._log_fp.flush()
            tail = (tail + chunk)[-2048:]
            if BOOT_READY_SENTINEL in tail:
                with self._lock:
                    self._boot_count += 1
                    self._boot_evt.set()
                self._reset_pending = False
                self._reset_tries = 0
                tail = tail.split(BOOT_READY_SENTINEL)[-1]
            if APPRESET_SENTINEL in tail:
                tail = tail.split(APPRESET_SENTINEL)[-1]
                self._trigger_qmp_reset()

    def graphics_lost(self) -> str:
        """Why the unit has no picture any more, or "". Without a window nobody can close its
        graphics process: it ends only by a fault (this computer's graphics card was reset), and
        whatever draws in the unit then waits for ever."""
        gpu = self.gpu
        if self.stopping or not self.headless_gpu or gpu is None or gpu.proc is None or gpu.proc.poll() is None:
            return ""
        return (f"the simulator's graphics process ended ({gpu.proc.returncode}): {gpu.last_words()}; "
                "not the unit's fault: see `journalctl -k` for a graphics card reset")

    def _note(self, text: str) -> None:
        if self._log_fp is not None:
            self._log_fp.write(f"\n[nbt-sim] {text}\n".encode("utf-8"))
            self._log_fp.flush()

    def _trigger_qmp_reset(self) -> None:
        self._reset_pending = True
        self._last_output = time.monotonic()
        try:
            with QmpClient(self.qmp_sock, timeout=10.0) as q:
                q.system_reset()
        except Exception as exc:
            self._note(f"QMP reset error: {exc}")

    def boot_count(self) -> int:
        with self._lock:
            return self._boot_count

    def wait_for_boot(self, min_count: int = 1, timeout: float = 90.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.boot_count() >= min_count:
                return
            if self.graphics_lost():
                raise RuntimeError(self.graphics_lost())
            if self.proc and self.proc.poll() is not None:
                raise RuntimeError(f"QEMU stopped while the unit booted ({self.proc.returncode}): {self._last_words()}")
            time.sleep(0.2)
        raise TimeoutError(f"Guest did not reach boot ready sentinel (count < {min_count}) within {timeout}s")

    def send_serial(self, line: str) -> None:
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write((line + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def read_serial_log(self) -> str:
        if not os.path.exists(self.serial_log_path):
            return ""
        with open(self.serial_log_path, "rb") as f:
            return f.read().decode("utf-8", errors="replace")

    def snapshots(self) -> Snapshots:
        return Snapshots(self.qmp_sock, self.gpu_sock if self.enable_gpu else None, self.run_dir)

    def qmp(self, timeout: float = 30.0) -> QmpClient:
        return QmpClient(self.qmp_sock, timeout=timeout)

    def stop(self) -> None:
        if self._lock_fp is None:
            return  # not started, or another process has this unit: its files stay
        self.stopping = True  # what ends now was ended here
        self._stop_evt.set()
        if self.proc is not None and self.proc.poll() is None:
            try:
                with QmpClient(self.qmp_sock, timeout=3.0) as q:
                    q.quit()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.proc.send_signal(signal.SIGTERM)
                try:
                    self.proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=2.0)
        if self._reader is not None:
            self._reader.join(timeout=2.0)
        if self._log_fp is not None:
            self._log_fp.close()
            self._log_fp = None
        if os.path.exists(self.qmp_sock):
            try:
                os.unlink(self.qmp_sock)
            except OSError:
                pass
        if self.gpu is not None:
            self.gpu.stop()
            self.gpu = None
        if self._lock_fp is not None:
            self._lock_fp.close()
            self._lock_fp = None
