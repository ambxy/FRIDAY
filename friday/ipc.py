"""Optional JARVIS daemon IPC client.

Uses Windows named pipes or Unix domain sockets. Falls back cleanly when
the daemon is unreachable so FRIDAY can run fully local.
"""
from __future__ import annotations

import json
import os
import socket
import sys
from typing import Any, Dict, Optional


class DaemonClient:
    """Minimal JARVIS daemon client."""

    def __init__(self, pipe_address: Optional[str] = None, timeout: float = 2.0):
        if pipe_address:
            self.address = pipe_address
        elif sys.platform == "win32":
            self.address = r"\\.\pipe\jarvis"
        else:
            self.address = "/tmp/jarvis"
        self.timeout = timeout

    def ping(self) -> bool:
        try:
            resp = self._request({"cmd": "ping"})
            return bool(resp.get("alive"))
        except Exception:
            return False

    def compile(self, raw: str, profile: str = "cli-agent", **kwargs) -> Dict[str, Any]:
        payload = {"cmd": "compile", "raw": raw, "profile": profile}
        payload.update(kwargs)
        return self._request(payload)

    def shutdown(self) -> Dict[str, Any]:
        return self._request({"cmd": "shutdown"})

    def _request(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        data = (json.dumps(payload) + "\n").encode("utf-8")

        if sys.platform == "win32" and self.address.startswith(r"\\.\pipe"):
            return self._request_windows_pipe(data)
        return self._request_unix_socket(data)

    def _request_windows_pipe(self, data: bytes) -> Dict[str, Any]:
        # Prefer pywin32 when available; otherwise treat as unreachable.
        try:
            import win32file  # type: ignore
            import win32pipe  # type: ignore
        except ImportError as exc:
            raise ConnectionError("win32 pipe support unavailable") from exc

        handle = win32file.CreateFile(
            self.address,
            win32file.GENERIC_READ | win32file.GENERIC_WRITE,
            0,
            None,
            win32file.OPEN_EXISTING,
            0,
            None,
        )
        try:
            win32file.WriteFile(handle, data)
            result, resp = win32file.ReadFile(handle, 65536)
            _ = result
            return json.loads(resp.decode("utf-8"))
        finally:
            win32file.CloseHandle(handle)

    def _request_unix_socket(self, data: bytes) -> Dict[str, Any]:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self.address)
            sock.sendall(data)
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
            raw = b"".join(chunks).decode("utf-8").strip()
            return json.loads(raw)
        finally:
            sock.close()


def try_daemon_compile(config, raw: str) -> Optional[Dict[str, Any]]:
    """Attempt compile via JARVIS daemon; return None on any failure."""
    daemon_cfg = config.get_daemon_config()
    address = daemon_cfg.get("pipe_address")
    client = DaemonClient(pipe_address=address)
    if not client.ping():
        return None
    try:
        return client.compile(raw)
    except Exception:
        return None
