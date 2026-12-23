# SPDX-License-Identifier: MPL-2.0
"""Host GPU compositor daemon (`nbt-sim-gpu`) lifecycle and control RPC."""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import time
from typing import Any, Optional

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_GPU_BIN = os.path.join(REPO_ROOT, "build", "host", "nbt-sim-gpu")


def gpu_rpc(ctrl_sock: str, payload: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
    """Send a single JSON command to nbt-sim-gpu's Unix control socket."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(ctrl_sock)
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        chunks: list[bytes] = []
        while True:
            data = s.recv(4096)
            if not data:
                break
            chunks.append(data)
            if b"\n" in data:
                break
    raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
    if not raw:
        raise RuntimeError(f"Empty response from GPU daemon at {ctrl_sock}")
    return json.loads(raw)


class GpuDaemon:
    """Supervises one host `nbt-sim-gpu` process bound to a VM run's ivshmem.bin."""

    def __init__(
        self,
        shm_path: str,
        ctrl_sock: str,
        log_path: str,
        headless: bool = True,
        width: int = 1440,
        height: int = 540,
        gpu_bin: str = DEFAULT_GPU_BIN,
        title: str = "",
    ) -> None:
        self.shm_path = shm_path
        self.ctrl_sock = ctrl_sock
        self.log_path = log_path
        self.headless = headless
        self.width = width
        self.height = height
        self.gpu_bin = gpu_bin
        self.title = title
        self.proc: Optional[subprocess.Popen[bytes]] = None
        self._log_fp = None

    def start(self, timeout: float = 10.0) -> dict[str, Any]:
        if not os.path.exists(self.gpu_bin):
            raise FileNotFoundError(
                f"Missing host GPU compositor binary {self.gpu_bin}; run `make host` or `nbt-sim init`"
            )
        if os.path.exists(self.ctrl_sock):
            os.unlink(self.ctrl_sock)
        os.makedirs(os.path.dirname(os.path.abspath(self.log_path)), exist_ok=True)
        self._log_fp = open(self.log_path, "wb")
        cmd = [
            self.gpu_bin,
            "--shm",
            self.shm_path,
            "--ctrl",
            self.ctrl_sock,
            "--headless" if self.headless else "--window",
            "--width",
            str(self.width),
            "--height",
            str(self.height),
        ]
        if self.title:
            cmd += ["--title", self.title]
        # Sound: played in a window, counted only when headless; NBT_SIM_AUDIO=on|off overrides.
        audio = os.environ.get("NBT_SIM_AUDIO", "")
        if audio in ("on", "off"):
            cmd += ["--audio", audio]
        self.proc = subprocess.Popen(
            cmd,
            stdout=self._log_fp,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        deadline = time.monotonic() + timeout
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"the picture did not start ({self.proc.returncode}): {self.last_words()}")
            if os.path.exists(self.ctrl_sock):
                try:
                    st = self.status(timeout=2.0)
                    if st.get("ok") and st.get("host_ready"):
                        return st
                except Exception as exc:
                    last_err = exc
            time.sleep(0.05)
        raise TimeoutError(f"nbt-sim-gpu control socket did not become ready: {last_err}")

    def last_words(self) -> str:
        """The end of its log."""
        with open(self.log_path, encoding="utf-8", errors="replace") as fh:
            lines = [line.strip().removeprefix("nbt-sim-gpu: ") for line in fh if line.strip()]
        return "; ".join(lines[-2:]) or f"see {self.log_path}"

    def status(self, timeout: float = 5.0) -> dict[str, Any]:
        return gpu_rpc(self.ctrl_sock, {"cmd": "status"}, timeout=timeout)

    def events(self, timeout: float = 2.0) -> list[str]:
        """The window's input since the last call: sim-most ctl words, or "drop <path>"."""
        return list(gpu_rpc(self.ctrl_sock, {"cmd": "events"}, timeout=timeout).get("events", []))

    def input(self, event: str, timeout: float = 2.0) -> None:
        """An input as if from the window (events() returns it)."""
        gpu_rpc(self.ctrl_sock, {"cmd": "input", "event": event}, timeout=timeout)

    def set_title(self, text: str, timeout: float = 2.0) -> None:
        gpu_rpc(self.ctrl_sock, {"cmd": "title", "text": text.replace('"', "'")}, timeout=timeout)

    def audio(self, timeout: float = 2.0) -> dict[str, Any]:
        """The unit's sound so far: frames, loud_frames (|sample| > 64), peak (since the
        last call), gaps, inputs playing now, device ("" when counted only)."""
        return gpu_rpc(self.ctrl_sock, {"cmd": "audio"}, timeout=timeout)

    def screenshot(self, out_path: str, timeout: float = 10.0) -> dict[str, Any]:
        return gpu_rpc(self.ctrl_sock, {"cmd": "screenshot", "path": os.path.abspath(out_path)}, timeout=timeout)

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            if os.path.exists(self.ctrl_sock):
                try:
                    gpu_rpc(self.ctrl_sock, {"cmd": "quit"}, timeout=2.0)
                except Exception:
                    pass
            try:
                self.proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self.proc.send_signal(signal.SIGTERM)
                try:
                    self.proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=2.0)
        self.proc = None
        if self._log_fp is not None:
            self._log_fp.close()
            self._log_fp = None
        if os.path.exists(self.ctrl_sock):
            try:
                os.unlink(self.ctrl_sock)
            except OSError:
                pass
