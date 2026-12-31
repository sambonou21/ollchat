"""Local relay bootstrap for OllChat.

When the configured relay is on loopback (ws://127.0.0.1:8787, localhost, ::1)
and nothing is listening there, the client spawns its own bundled relay as a
child process (the same executable in --run-relay mode once frozen), waits for
the port to accept connections, then lets the normal connect flow proceed.
The relay is stopped when the client closes its window.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from store import config_dir

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
READY_TIMEOUT = 12.0
PROBE_TIMEOUT = 0.25


def local_target(url: str) -> tuple[str, int] | None:
    """Return (host, port) when url is an unencrypted loopback websocket URL."""
    try:
        parts = urlsplit((url or "").strip())
        if parts.scheme.lower() != "ws":
            return None
        host = (parts.hostname or "").lower()
        if host not in LOCAL_HOSTS:
            return None
        port = parts.port or 80
    except ValueError:
        return None
    if not 1 <= port <= 65535:
        return None
    return host, port


def port_open(host: str, port: int, timeout: float = PROBE_TIMEOUT) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            return sock.connect_ex((host, port)) == 0
    except OSError:
        return False


def _bind_host(host: str) -> str:
    if host == "::1":
        return "::1"
    return "127.0.0.1"


def relay_command(host: str, port: int, db_path: str) -> list[str]:
    args = ["--run-relay", "--host", _bind_host(host), "--port", str(port), "--db", db_path]
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, os.path.join(BASE_DIR, "main.py"), *args]


def run_relay_cli(args: list[str]) -> int:
    """Entry point for OllChat.exe --run-relay ... (host/port/db/self-test/stats)."""
    from relay import server as relay_server
    return int(relay_server.main(args) or 0)


class RelaySupervisor:
    """Starts the bundled relay on loopback when the client needs it."""

    def __init__(self, db_path: str | None = None, log_path: str | None = None,
                 ready_timeout: float = READY_TIMEOUT) -> None:
        self.db_path = db_path or os.path.join(config_dir(), "relay-local.db")
        self.log_path = log_path or os.path.join(config_dir(), "relay-local.log")
        self.ready_timeout = ready_timeout
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._log_fh: Any = None

    def ensure(self, url: str) -> bool:
        """Make sure a local relay answers on url's host:port. No-op for remote URLs."""
        target = local_target(url)
        if target is None:
            return True
        host, port = target
        with self._lock:
            if port_open(host, port):
                return True
            if self._proc is None or self._proc.poll() is not None:
                self._spawn(host, port)
            deadline = time.monotonic() + self.ready_timeout
            while time.monotonic() < deadline:
                if port_open(host, port, 0.2):
                    return True
                if self._proc is not None and self._proc.poll() is not None:
                    break
                time.sleep(0.05)
            return port_open(host, port, 0.3)

    def _spawn(self, host: str, port: int) -> None:
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            self._log_fh = open(self.log_path, "ab")
        except OSError:
            self._log_fh = None
        cmd = relay_command(host, port, self.db_path)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=self._log_fh or subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                creationflags=flags,
                close_fds=True,
            )
        except OSError:
            self._proc = None

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=4)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=3)
                    except Exception:
                        pass
            if self._log_fh is not None:
                try:
                    self._log_fh.close()
                except OSError:
                    pass
                self._log_fh = None
