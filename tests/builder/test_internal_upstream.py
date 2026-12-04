"""Builder checks: upstream response wait (review #3) and Connection-listed headers (review #4)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from app.config import Config
from app.http1 import Body, Message, upstream_head
from app.server import ProxyServer
from tests.helpers import raw_exchange

IDLE = 0.5

Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], object]


async def _start_proxy(tmp_path: Path, response_timeout: float) -> ProxyServer:
    config = Config.model_validate(
        {
            "listen_port": 0,
            "ai_hosts": [],
            "policy": {"email": "redact", "ssn": "redact"},
            "ca_dir": str(tmp_path / "ca"),
            "idle_timeout_seconds": IDLE,
            "upstream_response_timeout_seconds": response_timeout,
            "shutdown_grace_seconds": 1,
        }
    )
    server = ProxyServer(config)
    await server.start()
    return server


def _upstream(delay: float | None) -> Callable[[], AsyncIterator[int]]:
    """A raw HTTP upstream that answers 200 after `delay` seconds, or never when None."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        if delay is None:
            await reader.read()
        else:
            await asyncio.sleep(delay)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            await writer.drain()
        writer.close()

    async def fixture() -> AsyncIterator[int]:
        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        yield server.sockets[0].getsockname()[1]
        server.close()

    return fixture


slow_upstream = pytest.fixture(_upstream(IDLE * 2))
silent_upstream = pytest.fixture(_upstream(None))


def _get(port: int) -> bytes:
    return f"GET http://127.0.0.1:{port}/ HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode()


async def test_internal_slow_upstream_answer_is_not_a_502(
    tmp_path: Path, slow_upstream: int
) -> None:
    # Given an upstream that thinks for longer than the idle timeout before answering
    proxy = await _start_proxy(tmp_path, response_timeout=5)
    try:
        # When a request goes through the proxy
        resp = await raw_exchange(proxy.port, _get(slow_upstream))
        # Then the client gets the upstream answer, not a 502
        assert resp.status == 200
        assert resp.body == b"ok"
    finally:
        await proxy.stop()


async def test_internal_upstream_that_never_answers_is_a_502(
    tmp_path: Path, silent_upstream: int
) -> None:
    # Given an upstream that never answers and a short response timeout
    proxy = await _start_proxy(tmp_path, response_timeout=IDLE)
    try:
        # Then the response timeout still ends the wait with a 502
        resp = await raw_exchange(proxy.port, _get(silent_upstream), timeout=IDLE + 2)
        assert resp.status == 502
    finally:
        await proxy.stop()


async def test_internal_passthrough_malformed_chunk_is_a_502(
    tmp_path: Path, silent_upstream: int
) -> None:
    # Given a non-AI host (ai_hosts is empty) and a chunked body with a bad chunk-size line
    proxy = await _start_proxy(tmp_path, response_timeout=5)
    try:
        data = (
            f"POST http://127.0.0.1:{silent_upstream}/ HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{silent_upstream}\r\nTransfer-Encoding: chunked\r\n\r\n"
            "zz\r\nhello\r\n0\r\n\r\n"
        ).encode()
        # When it is streamed through the passthrough path
        resp = await raw_exchange(proxy.port, data)
        # Then the exchange ends with a 502, not a hang or a crash (B3)
        assert resp.status == 502
    finally:
        await proxy.stop()


def test_internal_connection_cannot_drop_host_or_content_type() -> None:
    # Given a request whose Connection header lists end-to-end headers
    req = Message(
        ["POST", "/v1", "HTTP/1.1"],
        [
            ("Host", "api.example.com"),
            ("Connection", "host, content-type, x-hop"),
            ("Content-Type", "application/json"),
            ("X-Hop", "1"),
        ],
    )
    # When the upstream head is built
    head = upstream_head(req, "/v1", "api.example.com:443", Body(b"{}", True, False, b"{}"), b"{}")
    lines = head.decode("latin-1").split("\r\n")
    # Then Host and Content-Type survive, and a real hop-by-hop header is still dropped
    assert "Host: api.example.com" in lines
    assert "Content-Type: application/json" in lines
    assert not any(line.lower().startswith("x-hop") for line in lines)
