"""Builder checks: the raw CONNECT tunnel's idle timeout counts traffic in both directions."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.config import Config
from app.server import ProxyServer
from tests.helpers import RawConn

IDLE = 0.5
TICKS = 6  # one byte every 0.2 s: about 1.2 s in total, longer than IDLE
TICK = 0.2


async def _start_proxy(tmp_path: Path) -> ProxyServer:
    config = Config.model_validate(
        {
            "listen_port": 0,
            "ai_hosts": ["localhost"],
            "policy": {"email": "redact", "ssn": "redact"},
            "ca_dir": str(tmp_path / "ca"),
            "idle_timeout_seconds": IDLE,
            "shutdown_grace_seconds": 1,
        }
    )
    server = ProxyServer(config)
    await server.start()
    return server


@pytest.fixture
async def drip_upstream() -> AsyncIterator[int]:
    """A raw TCP server that sends one byte per TICK, TICKS times, and never reads."""

    async def handle(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            for _ in range(TICKS):
                await asyncio.sleep(TICK)
                writer.write(b"x")
                await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    yield server.sockets[0].getsockname()[1]
    server.close()
    await server.wait_closed()


@pytest.fixture
async def silent_upstream() -> AsyncIterator[int]:
    """A raw TCP server that accepts and never sends."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.read()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    yield server.sockets[0].getsockname()[1]
    server.close()


async def _open_tunnel(proxy: ProxyServer, port: int) -> RawConn:
    conn = await RawConn.connect(proxy.port)
    conn.send(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
    resp = await conn.response(connect=True)
    assert resp.status == 200
    return conn


async def test_internal_tunnel_stays_open_while_upstream_streams(
    tmp_path: Path, drip_upstream: int
) -> None:
    # Given a non-AI tunnel where only the upstream talks, for longer than the idle timeout
    proxy = await _start_proxy(tmp_path)
    try:
        conn = await _open_tunnel(proxy, drip_upstream)
        # When the client stays silent until the upstream finishes
        await conn.wait_closed(timeout=TICKS * TICK + 2)
        # Then every byte arrived: the tunnel was not cut at the idle timeout
        assert bytes(conn.buf) == b"x" * TICKS
    finally:
        await proxy.stop()


async def test_internal_tunnel_idle_both_ways_is_closed(
    tmp_path: Path, silent_upstream: int
) -> None:
    # Given a non-AI tunnel where neither side sends anything
    proxy = await _start_proxy(tmp_path)
    try:
        conn = await _open_tunnel(proxy, silent_upstream)
        # Then the proxy closes it shortly after the idle timeout
        await conn.wait_closed(timeout=IDLE + 1.5)
    finally:
        await proxy.stop()
