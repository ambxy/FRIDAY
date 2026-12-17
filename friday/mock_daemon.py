"""Mock JARVIS daemon for local IPC testing.

Speaks the same newline-delimited JSON protocol as friday.ipc.DaemonClient.

Transports:
  - tcp://HOST:PORT   — works everywhere (default for --tcp / tests)
  - \\\\.\\pipe\\NAME   — Windows named pipe (needs pywin32)
  - filesystem path   — Unix domain socket (needs AF_UNIX)

Usage:
    friday-mock-daemon --tcp
    friday-mock-daemon --address tcp://127.0.0.1:9876
    friday-mock-daemon --address \\\\.\\pipe\\jarvis
    python -m friday.mock_daemon --tcp
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from .ipc import parse_tcp_address


def build_ir(raw: str, profile: str = "cli-agent") -> Dict[str, Any]:
    """Deterministic IR compiler used by the mock daemon."""
    text = (raw or "").strip()
    lower = text.lower()
    scope: list[str] = []
    inferred: list[str] = []
    constraints = ["Ask for approval before side effects"]
    verification = ["Report stdout/stderr and exit code"]

    path_match = re.search(
        r'[A-Za-z]:\\[^\s"]+|/[^\s"]+|\./[^\s"]+|[\w./\\-]+\.\w+',
        text,
    )
    if re.search(r"\bread\b", lower) and path_match:
        path = path_match.group(0).strip("\"'")
        scope.append(path)
        inferred.append("Likely read_file adapter")
        goal = f"Read file {path}"
    elif any(k in lower for k in ("list adapters", "available adapters")):
        inferred.append("List adapters request")
        goal = "List available FRIDAY adapters"
    elif re.search(r"\b(run|execute|terminal|cmd)\b", lower):
        inferred.append("Likely terminal adapter")
        goal = text or "Run a terminal command"
    else:
        inferred.append("Compile-only or planning request")
        goal = text or "(empty prompt)"

    return {
        "goal": goal,
        "scope": scope,
        "constraints": constraints,
        "verification": verification,
        "context": [f"profile={profile}", "source=mock-jarvis-daemon"],
        "inferred": inferred,
    }


def handle_request(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch one protocol command."""
    cmd = str(payload.get("cmd", "")).lower()
    if cmd == "ping":
        return {"alive": True, "daemon": "mock-jarvis"}
    if cmd == "compile":
        raw = str(payload.get("raw", ""))
        profile = str(payload.get("profile", "cli-agent"))
        return {
            "ok": True,
            "ir": build_ir(raw, profile=profile),
            "daemon": "mock-jarvis",
        }
    if cmd == "shutdown":
        return {"ok": True, "shutdown": True}
    return {"ok": False, "error": f"unknown cmd: {cmd}"}


class MockJarvisDaemon:
    """In-process mock JARVIS daemon (thread-backed)."""

    def __init__(self, address: Optional[str] = None, timeout: float = 1.0):
        if address:
            self.address = address
        elif sys.platform == "win32":
            self.address = "tcp://127.0.0.1:9876"
        else:
            self.address = "/tmp/jarvis"
        self.timeout = timeout
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._server: Any = None
        self.is_running = False
        self._transport = self._detect_transport(self.address)

    @staticmethod
    def _detect_transport(address: str) -> str:
        if parse_tcp_address(address) is not None:
            return "tcp"
        if sys.platform == "win32" and address.startswith(r"\\.\pipe"):
            return "pipe"
        return "unix"

    def start(self) -> None:
        if self.is_running:
            return
        self._stop.clear()
        targets = {
            "tcp": self._serve_tcp,
            "pipe": self._serve_named_pipe,
            "unix": self._serve_unix_socket,
        }
        if self._transport == "unix":
            self._prepare_socket_path()
        self._thread = threading.Thread(target=targets[self._transport], daemon=True)
        self._thread.start()
        deadline = time.time() + 2.0
        while time.time() < deadline and not self.is_running and not self._stop.is_set():
            time.sleep(0.01)

    def stop(self) -> None:
        self._stop.set()
        if self._transport == "tcp":
            self._nudge_tcp()
        elif self._transport == "unix":
            self._nudge_unix()
        if self._server is not None:
            try:
                self._server.close()
            except Exception:
                pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self.is_running = False
        self._cleanup_socket_path()

    def _nudge_tcp(self) -> None:
        try:
            host, port = parse_tcp_address(self.address)  # type: ignore[misc]
            s = socket.create_connection((host, port), timeout=0.2)
            s.close()
        except Exception:
            pass

    def _nudge_unix(self) -> None:
        if not hasattr(socket, "AF_UNIX"):
            return
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(0.2)
            s.connect(self.address)
            s.close()
        except Exception:
            pass

    def _prepare_socket_path(self) -> None:
        path = Path(self.address)
        if path.parent and str(path.parent) not in (".", ""):
            path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            try:
                path.unlink()
            except OSError:
                pass

    def _cleanup_socket_path(self) -> None:
        if self._transport != "unix":
            return
        try:
            Path(self.address).unlink(missing_ok=True)
        except OSError:
            pass

    def _serve_tcp(self) -> None:
        try:
            host, port = parse_tcp_address(self.address)  # type: ignore[misc]
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((host, port))
            # Port 0 → OS assigns; rewrite address so clients can connect.
            bound_host, bound_port = server.getsockname()[:2]
            self.address = f"tcp://{bound_host}:{bound_port}"
            server.listen(5)
            server.settimeout(0.5)
            self._server = server
            self.is_running = True
        except Exception:
            self.is_running = False
            return
        self._accept_loop(server)

    def _serve_unix_socket(self) -> None:
        if not hasattr(socket, "AF_UNIX"):
            self.is_running = False
            return
        try:
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(self.address)
            server.listen(5)
            server.settimeout(0.5)
            self._server = server
            self.is_running = True
        except Exception:
            self.is_running = False
            return
        self._accept_loop(server)

    def _accept_loop(self, server: socket.socket) -> None:
        try:
            while not self._stop.is_set():
                try:
                    conn, _ = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    if self._stop.is_set():
                        break
                    self._handle_connection(conn)
        finally:
            try:
                server.close()
            except Exception:
                pass
            self.is_running = False

    def _handle_connection(self, conn: socket.socket) -> None:
        conn.settimeout(self.timeout)
        chunks: list[bytes] = []
        try:
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
                if b"\n" in chunk:
                    break
            raw = b"".join(chunks).decode("utf-8").strip()
            if not raw:
                return
            payload = json.loads(raw)
            response = handle_request(payload)
            if payload.get("cmd") == "shutdown":
                self._stop.set()
            conn.sendall((json.dumps(response) + "\n").encode("utf-8"))
        except Exception as exc:
            try:
                err = {"ok": False, "error": str(exc)}
                conn.sendall((json.dumps(err) + "\n").encode("utf-8"))
            except Exception:
                pass

    def _serve_named_pipe(self) -> None:
        try:
            import win32pipe  # type: ignore
            import win32file  # type: ignore
        except ImportError:
            self.is_running = False
            return

        self.is_running = True
        while not self._stop.is_set():
            pipe = None
            try:
                pipe = win32pipe.CreateNamedPipe(
                    self.address,
                    win32pipe.PIPE_ACCESS_DUPLEX,
                    win32pipe.PIPE_TYPE_MESSAGE
                    | win32pipe.PIPE_READMODE_MESSAGE
                    | win32pipe.PIPE_WAIT,
                    1,
                    65536,
                    65536,
                    1000,
                    None,
                )
                win32pipe.ConnectNamedPipe(pipe, None)
                _result, data = win32file.ReadFile(pipe, 65536)
                raw = data.decode("utf-8").strip()
                payload = json.loads(raw) if raw else {}
                response = handle_request(payload)
                if payload.get("cmd") == "shutdown":
                    self._stop.set()
                win32file.WriteFile(pipe, (json.dumps(response) + "\n").encode("utf-8"))
            except Exception:
                if self._stop.is_set():
                    break
            finally:
                if pipe is not None:
                    try:
                        win32file.CloseHandle(pipe)
                    except Exception:
                        pass
        self.is_running = False


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="friday-mock-daemon",
        description="Mock JARVIS daemon for FRIDAY IPC testing",
    )
    default_addr = (
        "tcp://127.0.0.1:9876" if sys.platform == "win32" else "/tmp/jarvis"
    )
    parser.add_argument(
        "--address",
        default=os.environ.get("FRIDAY_MOCK_DAEMON_ADDRESS", default_addr),
        help="tcp://host:port, named pipe, or Unix socket path",
    )
    parser.add_argument(
        "--tcp",
        action="store_true",
        help="Listen on tcp://127.0.0.1:9876 (portable; no pywin32 needed)",
    )
    parser.add_argument(
        "--socket-file",
        action="store_true",
        help="Use ~/.cache/friday/mock-jarvis.sock (Unix / AF_UNIX builds)",
    )
    args = parser.parse_args(argv)

    address = args.address
    if args.tcp:
        address = "tcp://127.0.0.1:9876"
    elif args.socket_file:
        cache = Path.home() / ".cache" / "friday"
        cache.mkdir(parents=True, exist_ok=True)
        address = str(cache / "mock-jarvis.sock")

    daemon = MockJarvisDaemon(address=address)
    print(f"Mock JARVIS daemon listening on {daemon.address}")
    print("Commands: ping | compile | shutdown")
    daemon.start()
    # Address may have been rewritten (tcp port 0 → ephemeral).
    if daemon.address != address:
        print(f"Bound address: {daemon.address}")
    if not daemon.is_running:
        print(
            "Failed to start mock daemon (check address / permissions / pywin32).",
            file=sys.stderr,
        )
        return 1
    try:
        while daemon.is_running and not daemon._stop.is_set():
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\nShutting down mock daemon.")
    finally:
        daemon.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
