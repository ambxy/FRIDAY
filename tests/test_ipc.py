"""Tests for JARVIS daemon IPC protocol and mock daemon."""
from __future__ import annotations

import time

import pytest

from friday.config import Config
from friday.ipc import DaemonClient, try_daemon_compile
from friday.mock_daemon import MockJarvisDaemon, build_ir, handle_request


def test_build_ir_creates_valid_ir():
    ir = build_ir("read ./README.md")
    assert isinstance(ir, dict)
    assert ir.get("goal")
    assert any("read_file" in str(v).lower() for v in ir.get("inferred", []))


def test_handle_request_ping():
    resp = handle_request({"cmd": "ping"})
    assert resp.get("alive") is True


def test_handle_request_compile():
    resp = handle_request({"cmd": "compile", "raw": "read ./README.md"})
    assert "ir" in resp
    assert isinstance(resp["ir"], dict)
    assert resp["ir"].get("goal")


def test_handle_request_unknown():
    resp = handle_request({"cmd": "unknown_cmd"})
    assert resp.get("ok") is False


def test_handle_request_shutdown():
    resp = handle_request({"cmd": "shutdown"})
    assert resp.get("shutdown") is True


def test_mock_daemon_inferred_fields():
    ir = build_ir("run pytest in the project")
    assert any("terminal" in str(v).lower() for v in ir.get("inferred", []))

    ir = build_ir(r"read C:\Users\Amber\file.md")
    assert any("read_file" in str(v).lower() for v in ir.get("inferred", []))


def test_try_daemon_compile_graceful_when_unreachable(tmp_path):
    cfg_path = tmp_path / "friday_config.toml"
    cfg_path.write_text(
        '[daemon]\nenabled = true\npipe_address = "tcp://127.0.0.1:1"\n',
        encoding="utf-8",
    )
    config = Config(str(cfg_path))
    assert try_daemon_compile(config, "read ./README.md") is None


@pytest.fixture
def tcp_daemon():
    """In-process mock daemon over TCP loopback (works without pywin32 / AF_UNIX)."""
    daemon = MockJarvisDaemon(address="tcp://127.0.0.1:0")
    daemon.start()
    deadline = time.time() + 2.0
    while time.time() < deadline and not daemon.is_running:
        time.sleep(0.02)
    assert daemon.is_running, "TCP mock daemon failed to start"
    yield daemon
    daemon.stop()


def test_mock_daemon_ping_over_tcp(tcp_daemon):
    client = DaemonClient(pipe_address=tcp_daemon.address, timeout=2.0)
    assert client.ping() is True


def test_mock_daemon_compile_over_tcp(tcp_daemon):
    client = DaemonClient(pipe_address=tcp_daemon.address, timeout=2.0)
    resp = client.compile("read ./README.md")
    assert "ir" in resp
    assert resp["ir"].get("goal")


def test_try_daemon_compile_with_running_daemon(tmp_path, tcp_daemon):
    cfg_path = tmp_path / "friday_config.toml"
    cfg_path.write_text(
        f'[daemon]\nenabled = true\npipe_address = "{tcp_daemon.address}"\n',
        encoding="utf-8",
    )
    config = Config(str(cfg_path))
    result = try_daemon_compile(config, "read ./README.md")
    assert result is not None
    assert result["ir"].get("goal")
