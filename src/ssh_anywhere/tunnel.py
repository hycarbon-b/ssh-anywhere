from __future__ import annotations

import ipaddress
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Iterator, TextIO


class TunnelError(RuntimeError):
    """An SSH server or tunnel could not start or stopped unexpectedly."""


_QUICK_URL = re.compile(
    r"https://([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.trycloudflare\.com)"
    r"(?=$|\s|[|\"'])"
)
_USERNAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*\Z")
_REGISTERED = "Registered tunnel connection"


def _validate_username(username: str) -> None:
    if not _USERNAME.fullmatch(username):
        raise ValueError("use a simple SSH login name (letters, digits, _, ., @, -)")


def _endpoint(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _find_binary(binary: str, program: str) -> str:
    path = shutil.which(binary)
    if not path:
        raise TunnelError(f"{program} not found: {binary!r}. Install it or provide its executable path.")
    return os.path.abspath(path)


def _probe_ssh(host: str, port: int, timeout: float) -> bool:
    """Read the server identification, not just an open TCP port."""
    deadline = time.monotonic() + timeout
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            pending = b""
            received = 0
            while received < 8192:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                sock.settimeout(remaining)
                block = sock.recv(min(1024, 8192 - received))
                if not block:
                    break
                received += len(block)
                pending += block
                while b"\n" in pending:
                    line, pending = pending.split(b"\n", 1)
                    if line.startswith(b"SSH-"):
                        return line.startswith((b"SSH-2.0-", b"SSH-1.99-"))
    except OSError:
        pass
    return False


@contextmanager
def _child(args: list[str], **kwargs) -> Iterator[subprocess.Popen[str]]:
    group = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, text=True, **group, **kwargs)
    try:
        yield process
    finally:
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        finally:
            if process.stdout is not None:
                process.stdout.close()


def _sshd_args(binary: str, config: Path, host: str, port: int) -> list[str]:
    common = ["-f", str(config.resolve()), "-p", str(port)]
    try:
        checked = subprocess.run(
            [binary, "-T", *common], capture_output=True, text=True, errors="replace", timeout=10
        )
    except subprocess.TimeoutExpired as exc:
        raise TunnelError("sshd configuration check timed out") from exc
    if checked.returncode:
        raise TunnelError(f"sshd configuration check failed: {checked.stderr.strip()}")

    listeners = {
        line.split(maxsplit=1)[1]
        for line in checked.stdout.splitlines()
        if line.startswith("listenaddress ")
    }
    endpoint = _endpoint(host, port)
    if listeners != {endpoint}:
        raise TunnelError(f"sshd config must listen only on {endpoint} (set ListenAddress explicitly)")
    return [binary, "-D", "-e", *common]


def _wait_for_sshd(process: subprocess.Popen[str], host: str, port: int) -> None:
    deadline = time.monotonic() + 10
    while (remaining := deadline - time.monotonic()) > 0:
        if (status := process.poll()) is not None:
            raise TunnelError(f"sshd exited during startup (exit {status}); see its logs above")
        if _probe_ssh(host, port, min(remaining, 0.5)) and process.poll() is None:
            return
        time.sleep(min(remaining, 0.1))
    raise TunnelError(f"sshd did not become ready on {_endpoint(host, port)}")


def _cloudflared_args(binary: str, config: Path, endpoint: str) -> list[str]:
    return [
        binary, "tunnel", "--config", str(config), "--no-autoupdate",
        "--loglevel", "info", "--output", "json", "--metrics", "127.0.0.1:0",
        "--url", f"ssh://{endpoint}",
    ]


def _message(line: str) -> str:
    try:
        parsed = json.loads(line)
    except ValueError:
        return line
    if isinstance(parsed, dict) and isinstance(parsed.get("message"), str):
        # Cloudflared sometimes places the underlying cause in a structured field.
        detail = parsed.get("error")
        return f"{parsed['message']}: {detail}" if detail else parsed["message"]
    return line


class _Logs:
    def __init__(self, stream: TextIO, verbose: bool) -> None:
        self._condition = threading.Condition()
        self._recent: deque[str] = deque(maxlen=8)
        self._hostname: str | None = None
        self._registered = False
        self._closed = False
        self._thread = threading.Thread(target=self._read, args=(stream, verbose), daemon=True)
        self._thread.start()

    def _read(self, stream: TextIO, verbose: bool) -> None:
        try:
            for raw in stream:
                line = raw.strip()
                if not line:
                    continue
                message = _message(line)
                with self._condition:
                    self._recent.append(message[:800])
                    if self._hostname is None and (match := _QUICK_URL.search(message)):
                        self._hostname = match[1]
                    if _REGISTERED in message:
                        self._registered = True
                    self._condition.notify_all()
                if verbose:
                    try:
                        print(line, file=sys.stderr, flush=True)
                    except (OSError, UnicodeError):
                        verbose = False
        except (OSError, ValueError):
            pass
        finally:
            with self._condition:
                self._closed = True
                self._condition.notify_all()

    def failure(self, message: str) -> TunnelError:
        with self._condition:
            if self._recent:
                message += "\nRecent cloudflared messages:\n  " + "\n  ".join(self._recent)
        return TunnelError(message)

    def await_ready(
        self, process: subprocess.Popen[str], timeout: float, sshd: subprocess.Popen[str] | None
    ) -> str:
        deadline = time.monotonic() + timeout
        with self._condition:
            while True:
                if sshd is not None and (status := sshd.poll()) is not None:
                    raise TunnelError(f"sshd exited (exit {status}); see its logs above")
                if self._closed:
                    status = process.poll()
                    reason = f"exit {status}" if status is not None else "log stream closed"
                    raise self.failure(f"cloudflared stopped during startup ({reason})")
                if self._hostname and self._registered and process.poll() is None:
                    return self._hostname
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self.failure(f"cloudflared did not register a Quick Tunnel within {timeout:g}s")
                self._condition.wait(timeout=min(remaining, 0.25))


class Tunnel:
    """A running tunnel; its lifetime is owned by the open_tunnel context manager."""

    def __init__(
        self,
        hostname: str,
        process: subprocess.Popen[str],
        logs: _Logs,
        sshd: subprocess.Popen[str] | None,
    ) -> None:
        self._hostname = hostname
        self._process = process
        self._logs = logs
        self._sshd = sshd

    @property
    def hostname(self) -> str:
        return self._hostname

    def ssh_command(self, username: str) -> str:
        """Return a command for a client with ssh and cloudflared on PATH."""
        _validate_username(username)
        return f'ssh -o "ProxyCommand=cloudflared access ssh --hostname %h" -l {username} {self.hostname}'

    def wait(self) -> None:
        """Block until the tunnel or the managed SSH server stops."""
        while True:
            if self._sshd is not None and (status := self._sshd.poll()) is not None:
                raise TunnelError(f"sshd exited (exit {status}); see its logs above")
            try:
                status = self._process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                continue
            raise self._logs.failure(f"cloudflared stopped (exit {status})")


@contextmanager
def open_tunnel(
    *,
    host: str = "127.0.0.1",
    port: int = 22,
    cloudflared: str = "cloudflared",
    timeout: float = 60,
    sshd_config: str | os.PathLike[str] | None = None,
    sshd: str = "sshd",
    verbose: bool = False,
) -> Iterator[Tunnel]:
    """Expose a loopback SSH listener until the context exits.

    Without sshd_config, the SSH server must already be running. With it,
    run a dedicated OpenSSH process with that preconfigured loopback listener.
    The public Quick Tunnel does not add any authentication to SSH.
    """
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError("host must be a numeric loopback IP") from None
    if not address.is_loopback or "%" in host:
        raise ValueError("host must be a numeric loopback IP")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("port must be an integer from 1 to 65535")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be a finite positive number")
    host = str(address)
    endpoint = _endpoint(host, port)
    connector = _find_binary(cloudflared, "cloudflared")

    with ExitStack() as stack:
        ssh_process = None
        if sshd_config is not None:
            sshd_binary = _find_binary(sshd, "sshd")
            # Do not accidentally forward a different process already using this port.
            try:
                in_use = socket.create_connection((host, port), timeout=0.5)
            except OSError:
                pass
            else:
                in_use.close()
                raise TunnelError(f"{endpoint} is already in use; choose another --port")
            ssh_process = stack.enter_context(_child(_sshd_args(sshd_binary, Path(sshd_config), host, port)))
            _wait_for_sshd(ssh_process, host, port)
        elif not _probe_ssh(host, port, timeout=2):
            raise TunnelError(f"no SSH server identified on {endpoint}; start sshd or check --host/--port")

        # Select an isolated empty config even when the user has a named tunnel configured.
        directory = stack.enter_context(tempfile.TemporaryDirectory(prefix="ssh-anywhere-"))
        config = Path(directory) / "config.yml"
        config.write_text("{}\n", encoding="utf-8")
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("TUNNEL_")}
        process = stack.enter_context(_child(
            _cloudflared_args(connector, config, endpoint),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace", env=env,
        ))
        assert process.stdout is not None
        logs = _Logs(process.stdout, verbose)
        hostname = logs.await_ready(process, timeout, ssh_process)
        yield Tunnel(hostname, process, logs, ssh_process)
