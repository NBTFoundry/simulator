# SPDX-License-Identifier: MPL-2.0
"""Minimal QEMU Machine Protocol (QMP) client over a Unix domain socket."""
from __future__ import annotations

import json
import socket
import time
from typing import Any, Dict, List, Optional


class QmpError(RuntimeError):
    """Raised when QEMU returns a QMP error response."""


class QmpClient:
    def __init__(self, sock_path: str, timeout: float = 30.0) -> None:
        self.sock_path = sock_path
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._buf = b""

    def connect(self) -> Dict[str, Any]:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self.sock_path)
        self._sock = s
        greeting = self._read_msg()
        self.execute("qmp_capabilities")
        return greeting

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def __enter__(self) -> "QmpClient":
        self.connect()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _read_msg(self) -> Dict[str, Any]:
        assert self._sock is not None
        while b"\n" not in self._buf:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise QmpError("QMP connection closed unexpectedly")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line.decode("utf-8"))

    def execute(self, cmd: str, arguments: Optional[Dict[str, Any]] = None) -> Any:
        assert self._sock is not None
        payload: Dict[str, Any] = {"execute": cmd}
        if arguments is not None:
            payload["arguments"] = arguments
        raw = (json.dumps(payload) + "\n").encode("utf-8")
        self._sock.sendall(raw)
        while True:
            msg = self._read_msg()
            if "event" in msg:
                continue
            if "error" in msg:
                err = msg["error"]
                raise QmpError(f"QMP {cmd} failed: {err.get('class')}: {err.get('desc')}")
            return msg.get("return")

    def hmp(self, command_line: str) -> str:
        res = self.execute("human-monitor-command", {"command-line": command_line})
        return str(res or "")

    def query_status(self) -> Dict[str, Any]:
        return self.execute("query-status")

    def savevm(self, name: str) -> float:
        t0 = time.monotonic()
        out = self.hmp(f"savevm {name}")
        dt = (time.monotonic() - t0) * 1000.0
        if "Error" in out or "error" in out.lower():
            raise QmpError(f"savevm {name} failed: {out.strip()}")
        return dt

    def loadvm(self, name: str) -> float:
        t0 = time.monotonic()
        out = self.hmp(f"loadvm {name}")
        dt = (time.monotonic() - t0) * 1000.0
        if "Error" in out or "error" in out.lower():
            raise QmpError(f"loadvm {name} failed: {out.strip()}")
        return dt

    def delvm(self, name: str) -> str:
        out = self.hmp(f"delvm {name}")
        if "Error" in out or "error" in out.lower():
            raise QmpError(f"delvm {name} failed: {out.strip()}")
        return out

    def list_snapshots(self) -> List[str]:
        out = self.hmp("info snapshots")
        names: List[str] = []
        in_table = False
        for line in out.splitlines():
            s = line.strip()
            if s.startswith("ID ") and "TAG" in s:
                in_table = True
                continue
            if not in_table or not s or s.startswith("There is no"):
                continue
            parts = s.split()
            if len(parts) >= 2 and (parts[0].isdigit() or parts[0] == "--"):
                names.append(parts[1])
        return names

    def system_reset(self) -> None:
        self.execute("system_reset")

    def quit(self) -> None:
        self.execute("quit")
