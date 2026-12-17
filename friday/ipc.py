"""Optional JARVIS daemon IPC client.

Transports (chosen by address shape):
  - Windows named pipe:  \\\\.\\pipe\\jarvis   (requires pywin32)
  - Unix domain socket:  /tmp/jarvis
  - TCP loopback:        tcp://127.0.0.1:9876  (testing / no pywin32)

Falls back cleanly when the daemon is unreachable so FRIDAY can run fully local.
"""
from __future__ import annotations

import json
import socket
import sys
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse


def parse_tcp_address(address: str) -> Optional[Tuple[str, int]]:
    """Return (host, port) for tcp://host:port addresses, else None."""
    if not address or not address.lower().startswith("tcp://"):
        return None
    parsed = urlparse(address)
    if not parsed.hostname or parsed.port is None:
        raise ValueError(f"invalid TCP daemon address: {address}")
    return parsed.hostname, parsed.port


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
        tcp = parse_tcp_address(self.address)
        if tcp is not None:
            return self._request_tcp(data, tcp[0], tcp[1])
        if sys.platform == "win32" and self.address.startswith(r"\\.\pipe"):
            return self._request_windows_pipe(data)
        return self._request_unix_socket(data)

    def _request_windows_pipe(self, data: bytes) -> Dict[str, Any]:
        try:
            import win32file  # type: ignore
        except ImportError as exc:
            raise ConnectionError("win32 pipe support unavailable; pip install friday-orchestrator[win32]") from exc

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
            _result, resp = win32file.ReadFile(handle, 65536)
            return json.loads(resp.decode("utf-8"))
        finally:
            win32file.CloseHandle(handle)

    def _request_unix_socket(self, data: bytes) -> Dict[str, Any]:
        if not hasattr(socket, "AF_UNIX"):
            raise ConnectionError("AF_UNIX sockets unavailable on this Python build")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self.address)
            sock.sendall(data)
            return self._recv_json(sock)
        finally:
            sock.close()

    def _request_tcp(self, data: bytes, host: str, port: int) -> Dict[str, Any]:
        sock = socket.create_connection((host, port), timeout=self.timeout)
        try:
            sock.settimeout(self.timeout)
            sock.sendall(data)
            return self._recv_json(sock)
        finally:
            sock.close()

    @staticmethod
    def _recv_json(sock: socket.socket) -> Dict[str, Any]:
        chunks: list[bytes] = []
        while True:
            chunk = sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
            if b"\n" in chunk:
                break
        raw = b"".join(chunks).decode("utf-8").strip()
        return json.loads(raw)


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
