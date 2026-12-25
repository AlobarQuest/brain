"""The runner, as a real process: two ports, one stop signal, and a public server that
outlives an admin failure."""

import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager

from src.core.serve import public_config


def _free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as s:
        return s.getsockname()[1]


@contextmanager
def _running(port: int, admin_port: int):
    env = {
        "PATH": os.environ["PATH"],
        "BRAIN_TYPE": "infra",
        "MCP_ACCESS_KEY": "a" * 64,
        "DATABASE_URL": "sqlite+aiosqlite:///:memory:",
        "POSTGRES_HOST": "h",
        "POSTGRES_USER": "u",
        "POSTGRES_PASSWORD": "p",
        "POSTGRES_DB": "d",
        "PORT": str(port),
        "ADMIN_PORT": str(admin_port),
    }
    process = subprocess.Popen(
        [sys.executable, "-m", "src.core.serve"], env=env, stderr=subprocess.PIPE, text=True
    )
    try:
        yield process
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()


def _status(port: int, path: str) -> int:
    """The status of a GET, waiting up to 20 seconds for the port to answer."""
    deadline = time.monotonic() + 20
    while True:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as exc:
            return exc.code
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.1)


def test_serves_both_ports_and_stops_on_sigterm():
    port, admin_port = _free_port(), _free_port()
    with _running(port, admin_port) as process:
        assert _status(port, "/api/health") == 200
        assert _status(admin_port, "/tools") == 200
        assert _status(port, "/tools") == 401
        process.send_signal(signal.SIGTERM)
        _, err = process.communicate(timeout=15)
    assert process.returncode == 0
    assert err.count("Finished server process") == 2


def test_public_server_survives_a_taken_admin_port():
    port = _free_port()
    with socket.create_server(("0.0.0.0", 0)) as taken:
        with _running(port, taken.getsockname()[1]) as process:
            assert _status(port, "/api/health") == 200
            process.send_signal(signal.SIGTERM)
            _, err = process.communicate(timeout=15)
    assert "admin screen is DOWN" in err


def test_a_taken_public_port_exits_nonzero():
    with socket.create_server(("0.0.0.0", 0)) as taken:
        with _running(taken.getsockname()[1], _free_port()) as process:
            process.communicate(timeout=20)
    assert process.returncode != 0


def test_public_server_disables_websockets():
    """uvicorn logs a websocket upgrade's full target, query string and key included,
    outside the access-log filter. The app serves no websockets, so none are accepted."""
    assert public_config(8000).ws == "none"
