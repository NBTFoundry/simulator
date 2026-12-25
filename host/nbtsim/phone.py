# SPDX-License-Identifier: MPL-2.0
"""A phone for the simulator: NBT Manager's paired-phone protocol (the manager's
PROTOCOL.md, "Paired-phone HTTP protocol 1") from the host, through the port QEMU
forwards to the unit's Wi-Fi (TargetSpec.phone_ip, SimSupervisor.phone_port).

The phone counts as paired earlier: its trust record is written in the guest, as the
manager keeps one after a pairing. What a phone asks for is still confirmed on the car
(install_package drives the review with the controller, through `sim-most ctl`)."""
from __future__ import annotations

import errno
import hashlib
import http.client
import os
import random
import subprocess
import tempfile
import time
from typing import Callable, Optional

from .manager import ssh_rc
from .qemu import SimSupervisor

MANAGER_ROOT = "/var/opt/nbt-manager"
DOMAIN = "NBT-REQ-1"
# The phone's own ports, taken in turn: 20000 and up, below those the host gives out itself.
FIRST_PORT, PORTS = 20000, 12000


def _openssl(*args: str, data: Optional[bytes] = None) -> bytes:
    return subprocess.run(["openssl", *args], input=data, capture_output=True, check=True).stdout


class SimPhone:
    """One phone with its own P-256 key: `key`, a file kept for the next time, else a temporary
    one that close() removes. `door`: it speaks to the closed manager's port (8081), which only
    opens it (wake)."""

    def __init__(self, sup: SimSupervisor, name: str = "Simulator phone", key: str = "", door: bool = False) -> None:
        if not sup.phone_port:
            raise RuntimeError(f"target {sup.target.id} has no phone Wi-Fi")
        self.sup = sup
        self.name = name
        self.port = sup.phone_port + (1000 if door else 0)
        self.host = f"{sup.target.phone_ip}:{8081 if door else 8080}"  # the Host header the manager expects
        self._dir = tempfile.TemporaryDirectory(prefix="nbt-sim-phone-")
        self.key = key or os.path.join(self._dir.name, "phone.pem")
        if not os.path.exists(self.key):
            _openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", self.key)
        self.public = _openssl("pkey", "-in", self.key, "-pubout", "-outform", "DER")[-65:]
        self.id = hashlib.sha256(self.public).hexdigest()
        self._nonce: Optional[str] = None
        self._port = random.randrange(PORTS)
        self.refused = 0  # requests sent again with a new nonce (403)

    def close(self) -> None:
        self._dir.cleanup()

    def trust(self) -> None:
        """The manager's record of this phone, as after a pairing (NBTPHONE1)."""
        record = f"NBTPHONE1\nname={self.name}\nkey={self.public.hex()}\npaired={int(time.time())}\n"
        folder = f"{MANAGER_ROOT}/trust/phones"
        rc, out, err = ssh_rc(
            self.sup,
            f"mkdir -p {folder} && chmod 700 {MANAGER_ROOT}/trust {folder} && "
            f"cat > {folder}/{self.id}.conf && chmod 600 {folder}/{self.id}.conf",
            stdin_data=record.encode(),
        )
        if rc:
            raise RuntimeError(f"phone record not written: {(out + err).strip()}")

    def _connect(self, timeout: float) -> http.client.HTTPConnection:
        """A connection from a port this phone has not used lately. QEMU shows the unit the
        host's source port, and the unit can leave one unanswered for about two minutes after
        its last connection closed; the host's own choice came back within that time now and then."""
        for _ in range(100):
            self._port = (self._port + 1) % PORTS
            conn = http.client.HTTPConnection(self.sup.target.default_ssh_host, self.port, timeout=timeout,
                                              source_address=("", FIRST_PORT + self._port))
            try:
                conn.connect()
                return conn
            except OSError as exc:
                conn.close()
                if exc.errno != errno.EADDRINUSE:
                    raise
        raise RuntimeError("no free port for the simulated phone")

    def _http(self, method: str, path: str, body: bytes = b"", headers: Optional[dict] = None,
              timeout: float = 30.0) -> tuple[int, bytes, dict]:
        conn = self._connect(timeout)
        try:
            conn.putrequest(method, path, skip_host=True)
            conn.putheader("Host", self.host)
            for name, value in (headers or {}).items():
                conn.putheader(name, value)
            conn.putheader("Content-Length", str(len(body)))
            conn.endheaders(body)
            response = conn.getresponse()
            data = response.read()
            got = dict(response.getheaders())
            if got.get("X-NBT-Nonce"):
                self._nonce = got["X-NBT-Nonce"]
            return response.status, data, got
        finally:
            conn.close()

    def request(self, method: str, path: str, body: bytes = b"", timeout: float = 30.0) -> tuple[int, bytes]:
        """A signed request: (HTTP status, body). Refused once with a nonce the manager no
        longer knows (it started again since): sent again with a new one. A question that was cut
        off is asked once more."""
        try:
            status, data = self._request(method, path, body, timeout)
        except (http.client.RemoteDisconnected, ConnectionResetError):  # its session closed meanwhile
            if method != "GET":
                raise
            time.sleep(1.0)
            self._nonce = None
            status, data = self._request(method, path, body, timeout)
        if status == 403:
            self.refused += 1
            self._nonce = None
            status, data = self._request(method, path, body, timeout)
        return status, data

    def _request(self, method: str, path: str, body: bytes, timeout: float) -> tuple[int, bytes]:
        nonce, self._nonce = self._nonce, None
        if nonce is None:
            status, _, _ = self._http("GET", "/v1/nonce")
            nonce, self._nonce = self._nonce, None
            if status != 200 or not nonce:
                raise RuntimeError(f"no nonce from the manager (HTTP {status})")
        digest = hashlib.sha256(body).hexdigest()
        canonical = f"{DOMAIN}\n{method}\n{path}\n{self.host}\n{nonce}\n{len(body)}\n{digest}\n".encode()
        signature = _openssl("dgst", "-sha256", "-sign", self.key, data=canonical)
        headers = {"X-NBT-Key": self.id, "X-NBT-Nonce": nonce, "X-NBT-Signature": signature.hex()}
        if method == "POST":
            headers["Content-Type"] = "application/octet-stream" if path in ("/v1/upload", "/v1/files/data") \
                else "text/plain"
        status, data, _ = self._http(method, path, body, headers, timeout)
        return status, data

    def status(self) -> list[str]:
        """This phone's last action: ["STATUS", state, message]."""
        _, data = self.request("GET", "/v1/status")
        return data.decode("utf-8", "replace").rstrip("\n").split("\t")

    def apps(self) -> dict[str, tuple[str, bool]]:
        """Installed applications: id -> (version, running)."""
        _, data = self.request("GET", "/v1/apps")
        apps = {}
        for line in data.decode("utf-8", "replace").splitlines()[1:]:
            fields = line.split("\t")
            if len(fields) >= 4:
                apps[fields[0]] = (fields[1], fields[3] == "1")
        return apps

    def wake(self) -> str:
        """Asks the door to open the manager: "opening", "open", or why not ("moving", "busy", ...)."""
        status, data = self.request("POST", "/v1/wake")
        return data.decode("utf-8", "replace").strip().removeprefix("WAKE\t") or f"HTTP {status}"

    def app_log(self, app: str) -> str:
        _, data = self.request("POST", "/v1/logs/app", f"{app}\n".encode())
        return data.decode("utf-8", "replace")


def ctl(sup: SimSupervisor, command: str) -> None:
    """The controller (sim-most), as a driver uses it."""
    rc, out, err = ssh_rc(sup, f"{sup.target.controller} ctl {command}")
    if rc:
        raise RuntimeError(f"sim-most ctl {command}: {(out + err).strip()}")


def touches(at: list[int]) -> list[str]:
    """For `ctl`: a finger put down and lifted, at the same place or eight steps further."""
    x, y, to_x, to_y = at if len(at) == 4 else at * 2
    way = [f"move {x + (to_x - x) * n // 8} {y + (to_y - y) * n // 8}" for n in range(1, 9)] if len(at) == 4 else []
    return [f"touch {step}" for step in (f"down {x} {y}", *way, f"up {to_x} {to_y}")]


def finger(sup: SimSupervisor, at: list[int]) -> None:
    """touches() in one command: one for each step would keep the unit busy with SSH for seconds, and in a
    sweep, whose SSH goes before everything, nothing else would run meanwhile."""
    rc, out, err = ssh_rc(sup, " && ".join(f"{sup.target.controller} ctl {step}" for step in touches(at)))
    if rc:
        raise RuntimeError(f"sim-most ctl touch: {(out + err).strip()}")


def wait_for(probe: Callable[[], bool], timeout: float, step: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if probe():
            return True
        time.sleep(step)
    return probe()


def install_package(phone: SimPhone, package: str, timeout: float = 180.0, log: Callable[[str], None] = print,
                    confirm: bool = True, shown: Optional[Callable[[], bool]] = None) -> list[str]:
    """Upload an application package (.nbt) from the phone and confirm it on the car:
    Install on the review (Cancel has the focus: one turn up, a press; confirm=False leaves
    that to a person; shown: whether the review is on the screen, waited for first). The
    manager must be on the screen. The last status:
    ["STATUS", "installed", ...] when it worked."""
    with open(package, "rb") as fh:
        body = fh.read()
    # Busy with a job of its own (it has just started), the manager refuses an upload with the
    # same word as an unknown phone: tried again, as the phone app does.
    for attempt in range(9):
        if attempt:
            time.sleep(1.0)
        status, data = phone.request("POST", "/v1/upload", body, timeout=timeout)
        if status not in (403, 409, 503):
            break
    log(f"upload {os.path.basename(package)}: HTTP {status} {data.decode('utf-8', 'replace').strip()}")
    if status != 202:
        why = phone.status()  # the answer itself is one word for every reason
        return why if why[1:2] == ["failed"] else data.decode("utf-8", "replace").rstrip("\n").split("\t")
    last = [""]

    def settled() -> bool:
        last[0] = phone.status()
        return last[0][1] not in ("waiting", "receiving") if len(last[0]) > 1 else False

    wait_for(settled, timeout)
    if last[0][1:2] != ["verified"]:
        return last[0]
    def done() -> bool:
        last[0] = phone.status()
        return last[0][1] in ("installed", "failed", "cancelled") if len(last[0]) > 1 else False

    def moved() -> bool:
        return done() or (len(last[0]) > 1 and last[0][1] != "verified")

    if confirm:
        # A press on a review drawn before the package was verified only redraws it (focus back
        # on Cancel): pressed again then, as a driver would.
        if shown:
            wait_for(shown, 15.0, 0.3)
        for _ in range(3):
            time.sleep(1.0)  # the review on the screen
            ctl(phone.sup, "turn -1")
            ctl(phone.sup, "push")
            if wait_for(moved, 5.0):
                break
    wait_for(done, timeout)
    return last[0]
