# SPDX-License-Identifier: MPL-2.0
"""SSH helper for QNX 6.5 guest sshd (uses SSH_ASKPASS, no sshpass required)."""
from __future__ import annotations

import os
import shlex
import socket
import stat
import subprocess
import tempfile
import time
from typing import Optional


def wait_for_tcp(host: str, port: int, timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1.5):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def wait_for_ssh(
    host: str,
    port: int,
    user: str,
    password: str,
    timeout: float = 60.0,
) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        rem = deadline - time.monotonic()
        if rem <= 0:
            return False
        if not wait_for_tcp(host, port, timeout=min(5.0, rem)):
            continue
        try:
            res = run_ssh(
                host=host,
                port=port,
                user=user,
                password=password,
                command="echo NBT_SSH_OK",
                timeout=min(10.0, max(3.0, deadline - time.monotonic())),
            )
        except subprocess.TimeoutExpired:  # sshd up but slow to answer (a busy emulated guest): again
            continue
        if res.returncode == 0 and b"NBT_SSH_OK" in res.stdout:
            return True
        time.sleep(1.0)
    return False


def _ssh_base_args(host: str, port: int, user: str) -> list[str]:
    return [
        "ssh",
        "-T",
        "-p",
        str(port),
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        "-o",
        "LogLevel=ERROR",
        "-o",
        "PreferredAuthentications=password",
        "-o",
        "PubkeyAuthentication=no",
        "-o",
        "NumberOfPasswordPrompts=1",
        "-o",
        "HostKeyAlgorithms=+ssh-rsa",
        "-o",
        "KexAlgorithms=+diffie-hellman-group14-sha1,diffie-hellman-group-exchange-sha1,diffie-hellman-group1-sha1",
        "-o",
        "MACs=+hmac-sha1",
        "-o",
        "Ciphers=+aes128-cbc,aes256-cbc,3des-cbc",
        "-o",
        "ConnectTimeout=10",
        f"{user}@{host}",
    ]


def _make_askpass_env(password: str, tmpdir: str) -> dict[str, str]:
    script = os.path.join(tmpdir, "askpass.sh")
    with open(script, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\n")
        f.write("printf '%s\\n' \"$NBT_SIM_SSH_PW\"\n")
    os.chmod(script, stat.S_IRUSR | stat.S_IXUSR)
    env = os.environ.copy()
    env["NBT_SIM_SSH_PW"] = password
    env["SSH_ASKPASS"] = script
    env["SSH_ASKPASS_REQUIRE"] = "force"
    env.setdefault("DISPLAY", ":0")
    return env


def run_ssh(
    host: str,
    port: int,
    user: str,
    password: str,
    command: str,
    stdin_data: Optional[bytes] = None,
    login_shell: bool = False,
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[bytes]:
    if login_shell:
        if "'" in command:
            raise ValueError("login_shell command must not contain single quotes")
        remote_cmd = f"/bin/sh -l -c '{command}'"
    else:
        remote_cmd = command

    args = _ssh_base_args(host, port, user) + [remote_cmd]
    with tempfile.TemporaryDirectory(prefix="nbt-sim-ssh-") as tmpdir:
        env = _make_askpass_env(password, tmpdir)
        return subprocess.run(
            args,
            input=stdin_data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=timeout,
            start_new_session=True,
        )


def interactive_ssh(host: str, port: int, user: str, password: str, remote_cmd: Optional[str] = None) -> int:
    args = _ssh_base_args(host, port, user)
    if remote_cmd:
        args.append(remote_cmd)
    else:
        # Remove -T for interactive PTY
        args.remove("-T")
    with tempfile.TemporaryDirectory(prefix="nbt-sim-ssh-") as tmpdir:
        env = _make_askpass_env(password, tmpdir)
        proc = subprocess.run(args, env=env, start_new_session=False)
        return proc.returncode


def quote_qnx_path(path: str) -> str:
    return shlex.quote(path)
