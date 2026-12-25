"""Run the public app and the admin app in one process, on two ports.

One process, so both use the same engine. The public server matters more: if the admin
port can't open or the admin app fails, that is logged and the public server keeps running.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import socket
import sys
from collections.abc import Iterator
from contextlib import contextmanager

import uvicorn

from src.core.admin.app import create_admin_app
from src.core.config import get_settings

logger = logging.getLogger("uvicorn.error")

_STARTUP_FAILURE = 3  # the exit code uvicorn's own runner uses
_HOST = "0.0.0.0"


class _Server(uvicorn.Server):
    """uvicorn's signal handling assumes one server in the process; ``serve`` handles both."""

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


def public_config(port: int) -> uvicorn.Config:
    # ws="none": uvicorn logs a websocket upgrade's query string, which can hold a key.
    return uvicorn.Config("src.core.app:create_app", factory=True, ws="none", host=_HOST, port=port)


def _admin_server() -> _Server | None:
    try:
        # log_config=None: the public config has set logging up already.
        return _Server(uvicorn.Config(create_admin_app(), ws="none", log_config=None))
    except Exception:
        logger.exception("admin screen is DOWN: its app could not be built")
        return None


async def _run_admin(server: _Server, port: int) -> None:
    try:
        with socket.create_server((_HOST, port)) as sock:
            logger.info("admin screen on port %s", port)
            await server.serve(sockets=[sock])
    except Exception:
        logger.exception("admin screen is DOWN: port %s", port)


async def serve(public: _Server, admin_port: int) -> bool:
    """Run until a stop signal. Returns whether the public server ever started."""
    admin = _admin_server()

    def stop() -> None:
        for server in (public, admin):
            if server is not None:
                server.should_exit = True

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop)

    admin_task = asyncio.create_task(_run_admin(admin, admin_port)) if admin else None
    await public.serve()
    stop()
    if admin_task is not None:
        await admin_task
    return public.started


def main() -> None:
    settings = get_settings()
    config = public_config(settings.port)
    started = asyncio.run(
        serve(_Server(config), settings.admin_port), loop_factory=config.get_loop_factory()
    )
    if not started:
        sys.exit(_STARTUP_FAILURE)


if __name__ == "__main__":
    main()
