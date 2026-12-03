"""Version 3: raw tunnel idle rule (FR-22), Host and Content-Type survive Connection (FR-23),
upstream response timeout (FR-24).

Scenarios 53-61 and FM-22..FM-27 in design.md. Each proxy gets its own `Config.model_validate`
(design.md A16): the "tunnel config" (idle 0.5 s, raw tunnel to 127.0.0.1) or the "timeout
config" (idle 1 s, response wait 5 s, plain HTTP). Small raw upstreams are local helpers here.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest
import yaml

from app.config import Config, load_config
from app.main import main
from app.server import ProxyServer
from tests.conftest import ProxyHarness
from tests.helpers import (
    OK_BODY,
    MockUpstream,
    RawConn,
    assert_proxy_error,
    eventually,
    raw_exchange,
    request_bytes,
)

TUNNEL_IDLE = 0.5
TICK = 0.2
TICKS = 6  # one byte every 0.2 s, 6 times: about 1.2 s, longer than TUNNEL_IDLE

Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]


# --------------------------------------------------------------------------- proxies


def _config(tmp_path: Path, **extra: Any) -> Config:
    data: dict[str, Any] = {
        "listen_host": "127.0.0.1",
        "listen_port": 0,
        "ai_hosts": ["localhost"],
        "policy": {"email": "redact", "ssn": "redact"},
        "max_body_bytes": 1024,
        "shutdown_grace_seconds": 1,
        "ca_dir": str(tmp_path / "ca"),
    }
    data.update(extra)
    return Config.model_validate(data)


@contextlib.asynccontextmanager
async def running(config: Config) -> AsyncIterator[ProxyServer]:
    server = ProxyServer(config)
    await server.start()
    try:
        yield server
    finally:
        await server.stop()


def tunnel_proxy(tmp_path: Path) -> contextlib.AbstractAsyncContextManager[ProxyServer]:
    """The "tunnel config": 127.0.0.1 is not an AI host, so CONNECT gives a raw tunnel."""
    return running(_config(tmp_path, ai_hosts=["localhost"], idle_timeout_seconds=TUNNEL_IDLE))


def timeout_proxy(tmp_path: Path) -> contextlib.AbstractAsyncContextManager[ProxyServer]:
    """The "timeout config": idle 1 s, upstream response wait 5 s."""
    return running(
        _config(
            tmp_path,
            ai_hosts=[],
            idle_timeout_seconds=1,
            upstream_response_timeout_seconds=5,
        )
    )


# --------------------------------------------------------------------------- raw upstreams


class RawUpstream:
    """A raw TCP server on 127.0.0.1 that runs `handler` per connection; yields the port."""

    def __init__(self, handler: Handler) -> None:
        self._handler = handler
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            await self._handler(reader, writer)
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()

    async def __aenter__(self) -> int:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port: int = self._server.sockets[0].getsockname()[1]
        return port

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        assert self._server is not None
        self._server.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)


async def drip_handler(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Never reads; sends `x` every TICK, TICKS times, then closes."""
    for _ in range(TICKS):
        await asyncio.sleep(TICK)
        writer.write(b"x")
        await writer.drain()


async def silent_handler(reader: asyncio.StreamReader, _writer: asyncio.StreamWriter) -> None:
    """Reads until the peer closes and never sends."""
    while await reader.read(65536):
        pass


async def echo_on_newline_handler(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """Sends nothing until it has seen `\\n`, then echoes every byte received and closes."""
    data = await reader.readuntil(b"\n")
    writer.write(data)
    await writer.drain()


async def early_hints_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Scenario 59: `103 Early Hints` at once, the final `200` after 2 s."""
    await reader.readuntil(b"\r\n\r\n")
    writer.write(b"HTTP/1.1 103 Early Hints\r\nLink: </a>\r\n\r\n")
    await writer.drain()
    await asyncio.sleep(2.0)
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
    await writer.drain()


async def body_pause_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Scenario 60: head plus `12345` at once, a 3 s pause, then `67890`."""
    await reader.readuntil(b"\r\n\r\n")
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n12345")
    await writer.drain()
    await asyncio.sleep(3.0)
    writer.write(b"67890")
    await writer.drain()


# --------------------------------------------------------------------------- client helpers


async def open_tunnel(proxy: ProxyServer, port: int) -> RawConn:
    conn = await RawConn.connect(proxy.port)
    conn.send(f"CONNECT 127.0.0.1:{port} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode())
    resp = await conn.response(connect=True)
    assert resp.status == 200
    return conn


def get_bytes(port: int, headers: list[tuple[str, str]] | None = None) -> bytes:
    return request_bytes("GET", f"http://127.0.0.1:{port}/", f"127.0.0.1:{port}", headers)


def post_with_connection(port: int, connection: str) -> bytes:
    """Scenario 53's request with the given `Connection` value."""
    return request_bytes(
        "POST",
        f"http://127.0.0.1:{port}/",
        f"127.0.0.1:{port}",
        [("Connection", connection), ("X-Foo", "1"), ("Content-Type", "text/plain")],
        b"mail a@b.io",
    )


def assert_host_and_content_type_kept(mock: MockUpstream, index: int, x_foo_listed: bool) -> None:
    """Scenario 53 / FM-24 expectations on the mock's recorded request number `index`."""
    rec = mock.requests[index]
    assert rec.header_values("Host") == [f"127.0.0.1:{mock.port}"], rec.headers
    assert rec.header_values("Content-Type") == ["text/plain"], rec.headers
    if x_foo_listed:
        assert not rec.has_header("X-Foo"), rec.headers
    assert not rec.has_header("Connection"), rec.headers
    assert rec.body == b"mail [REDACTED_EMAIL]"
    assert rec.header_values("Content-Length") == ["21"], rec.headers


async def silent_client_case(proxy: ProxyServer) -> None:
    """FM-22 case 1 / scenario 55: only the upstream talks."""
    async with RawUpstream(drip_handler) as port:
        conn = await open_tunnel(proxy, port)
        try:
            await conn.wait_closed(timeout=3.5)
            assert bytes(conn.buf) == b"x" * TICKS
        finally:
            conn.close()


async def silent_upstream_case(proxy: ProxyServer) -> None:
    """FM-22 case 2: only the client talks; the upstream answers once it sees `\\n`."""
    async with RawUpstream(echo_on_newline_handler) as port:
        conn = await open_tunnel(proxy, port)
        try:
            started = time.monotonic()
            for _ in range(TICKS):
                await asyncio.sleep(TICK)
                assert not conn.closed.is_set(), "tunnel cut while the client was talking"
                conn.send(b"y")
            conn.send(b"\n")
            await conn.wait_closed(timeout=3.5 - (time.monotonic() - started))
            assert bytes(conn.buf) == b"y" * TICKS + b"\n"
        finally:
            conn.close()


async def assert_idle_tunnel_closed(proxy: ProxyServer) -> None:
    """Scenario 57 / FM-23: both sides silent, closed between 0.4 s and 2.0 s after the 200."""
    async with RawUpstream(silent_handler) as port:
        conn = await open_tunnel(proxy, port)
        try:
            established = time.monotonic()
            await conn.wait_closed(timeout=3.0)
            elapsed = time.monotonic() - established
            assert 0.4 <= elapsed <= 2.0, elapsed
            await eventually(lambda: proxy.active_connections == 0, timeout=1.0)
        finally:
            conn.close()


async def early_hints_case(proxy: ProxyServer) -> None:
    """Scenario 59 / FM-25 case 2: 103 then 200 after 2 s, all within 6 s, never a 502."""
    async with RawUpstream(early_hints_handler) as port:
        conn = await RawConn.connect(proxy.port)
        try:
            started = time.monotonic()
            conn.send(get_bytes(port))
            interim = await conn.response(timeout=6.0)
            assert interim.head.startswith(b"HTTP/1.1 103 Early Hints"), interim.head
            final = await conn.response(timeout=6.0 - (time.monotonic() - started))
            assert final.head.startswith(b"HTTP/1.1 200 OK"), final.head
            assert final.body == b"ok"
            assert b"bad_gateway" not in final.body
            assert b" 502 " not in interim.head + final.head
        finally:
            conn.close()


async def slow_mock_case(proxy: ProxyServer, mock: MockUpstream) -> None:
    """Scenario 54 / FM-25 case 1: the mock answers after 2 s (longer than idle 1 s)."""
    mock.delay = 2.0
    resp = await raw_exchange(proxy.port, get_bytes(mock.port), timeout=6.0)
    assert resp.status == 200, resp.body
    assert resp.body == OK_BODY
    assert b"bad_gateway" not in resp.body


async def assert_body_stall_closes(proxy: ProxyServer) -> None:
    """Scenario 60 / FM-27: a 3 s body pause ends the response at the 1 s idle timeout."""
    async with RawUpstream(body_pause_handler) as port:
        conn = await RawConn.connect(proxy.port)
        try:
            started = time.monotonic()
            conn.send(get_bytes(port))
            await conn.wait_closed(timeout=3.5)
            elapsed = time.monotonic() - started
            data = bytes(conn.buf)
            assert data.startswith(b"HTTP/1.1 200"), data
            assert data.endswith(b"12345"), data
            assert b"67890" not in data
            assert elapsed < 2.5, elapsed
        finally:
            conn.close()


# --------------------------------------------------------------------------- examples


async def test_example_connection_cannot_strip_host_or_content_type(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the default test config and the mock
    proxy = await proxies.start()
    # When the client's Connection header lists host, content-type and x-foo
    resp = await raw_exchange(
        proxy.port, post_with_connection(mock_http.port, "host, content-type, x-foo")
    )
    # Then the request succeeds and the mock got Host and Content-Type but not X-Foo
    assert resp.status == 200, resp.body
    assert len(mock_http.requests) == 1
    assert_host_and_content_type_kept(mock_http, 0, x_foo_listed=True)


async def test_example_slow_upstream_head_is_not_502(
    tmp_path: Path, mock_http: MockUpstream
) -> None:
    # Given the timeout config (idle 1 s, response wait 5 s) and a mock answering after 2 s
    async with timeout_proxy(tmp_path) as proxy:
        # When the client sends a GET through the proxy
        # Then it gets the mock's 200, not a 502 at the idle timeout
        await slow_mock_case(proxy, mock_http)


async def test_example_tunnel_with_silent_client_stays_open(tmp_path: Path) -> None:
    # Given the tunnel config and an upstream that sends `x` every 0.2 s, 6 times, then closes
    async with tunnel_proxy(tmp_path) as proxy:
        # When the client opens the tunnel and sends nothing
        # Then it reads exactly `xxxxxx` before the tunnel closes
        await silent_client_case(proxy)


# --------------------------------------------------------------------------- boundaries


def test_edge_response_timeout_config_default_and_small_value(tmp_path: Path) -> None:
    # Given config files without the key and with 0.5
    base: dict[str, Any] = {"ai_hosts": [], "policy": {"email": "redact", "ssn": "redact"}}
    absent = tmp_path / "absent.yaml"
    absent.write_text(yaml.safe_dump(base), encoding="utf-8")
    small = tmp_path / "small.yaml"
    small.write_text(
        yaml.safe_dump({**base, "upstream_response_timeout_seconds": 0.5}), encoding="utf-8"
    )
    # When they are loaded
    default_cfg = load_config(absent)
    small_cfg = load_config(small)
    # Then the default is 600 (idle stays 60) and 0.5 is accepted as is
    assert default_cfg.upstream_response_timeout_seconds == 600
    assert default_cfg.idle_timeout_seconds == 60
    assert small_cfg.upstream_response_timeout_seconds == 0.5


@pytest.mark.parametrize("value", [0, -1, "soon"], ids=["zero", "negative", "not-a-number"])
def test_edge_response_timeout_config_invalid_is_startup_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: object
) -> None:
    # Given a config file with an invalid upstream_response_timeout_seconds
    path = tmp_path / "bad.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "listen_port": 0,
                "ai_hosts": [],
                "policy": {"email": "redact", "ssn": "redact"},
                "upstream_response_timeout_seconds": value,
            }
        ),
        encoding="utf-8",
    )
    # When the CLI starts with it
    code = main(["--config", str(path)])
    _, err = capsys.readouterr()
    # Then it exits 2 with one `config error:` line naming the key
    assert code == 2
    lines = err.strip().splitlines()
    assert len(lines) == 1, err
    assert lines[0].startswith("config error:")
    assert "upstream_response_timeout_seconds" in lines[0]


async def test_edge_idle_tunnel_closes_after_timeout(tmp_path: Path) -> None:
    # Given the tunnel config and an upstream that never sends
    async with tunnel_proxy(tmp_path) as proxy:
        # When the client opens the tunnel and both sides stay silent
        # Then the proxy closes it between 0.4 s and 2.0 s, and no connection is left
        await assert_idle_tunnel_closed(proxy)


async def test_edge_connection_tokens_are_case_insensitive(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the default test config
    proxy = await proxies.start()
    # When Connection lists `Content-Type, HOST` in mixed case
    resp = await raw_exchange(
        proxy.port, post_with_connection(mock_http.port, "Content-Type, HOST")
    )
    # Then the mock still gets exactly one Host and one Content-Type with the client's values
    assert resp.status == 200, resp.body
    rec = mock_http.requests[0]
    assert rec.header_values("Host") == [f"127.0.0.1:{mock_http.port}"], rec.headers
    assert rec.header_values("Content-Type") == ["text/plain"], rec.headers
    assert not rec.has_header("Connection"), rec.headers


async def test_edge_interim_head_uses_response_timeout(tmp_path: Path) -> None:
    # Given the timeout config and an upstream sending 103 at once and 200 after 2 s
    async with timeout_proxy(tmp_path) as proxy:
        # When the client sends a GET
        # Then it receives the 103, then the 200 with body `ok`, never a 502
        await early_hints_case(proxy)


async def test_edge_body_pause_hits_idle_timeout(tmp_path: Path) -> None:
    # Given the timeout config and an upstream pausing 3 s in the middle of its body
    async with timeout_proxy(tmp_path) as proxy:
        # When the client sends a GET
        # Then it gets the head and `12345`, and the proxy closes in under 2.5 s
        await assert_body_stall_closes(proxy)


async def test_edge_connection_close_and_host(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the default test config
    proxy = await proxies.start()
    conn = await RawConn.connect(proxy.port)
    try:
        # When the client sends `Connection: close, host`
        conn.send(get_bytes(mock_http.port, [("Connection", "close, host")]))
        resp = await conn.response()
        # Then the mock gets the client's Host and the proxy still closes after the 200
        assert resp.status == 200, resp.body
        assert mock_http.requests[0].header_values("Host") == [f"127.0.0.1:{mock_http.port}"]
        await conn.wait_closed(timeout=2.0)
    finally:
        conn.close()


# --------------------------------------------------------------------------- risks


async def test_risk_fm22_tunnel_not_cut_while_one_side_talks(tmp_path: Path) -> None:
    """FM-22: a raw tunnel is cut while one side is still talking (silent client, silent
    upstream)."""
    async with tunnel_proxy(tmp_path) as proxy:
        await asyncio.gather(silent_client_case(proxy), silent_upstream_case(proxy))


async def test_risk_fm23_idle_tunnel_closed_after_timeout(tmp_path: Path) -> None:
    """FM-23: a fully idle raw tunnel is never closed, or is closed at once."""
    async with tunnel_proxy(tmp_path) as proxy:
        await assert_idle_tunnel_closed(proxy)


async def test_risk_fm24_connection_cannot_strip_host_or_content_type(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-24: `Connection` strips Host or Content-Type from the upstream request."""
    proxy = await proxies.start()
    for index, connection in enumerate(["host, content-type, x-foo", "Content-Type, HOST"]):
        resp = await raw_exchange(proxy.port, post_with_connection(mock_http.port, connection))
        assert resp.status == 200, (connection, resp.body)
        assert len(mock_http.requests) == index + 1
        assert_host_and_content_type_kept(mock_http, index, x_foo_listed="x-foo" in connection)


async def test_risk_fm25_slow_upstream_head_is_not_502(
    tmp_path: Path, mock_http: MockUpstream
) -> None:
    """FM-25: a slow model answer is cut with 502 because the idle timeout guards the head."""
    async with timeout_proxy(tmp_path) as proxy:
        await asyncio.gather(slow_mock_case(proxy, mock_http), early_hints_case(proxy))


async def test_risk_fm26_silent_upstream_gets_502_at_response_timeout(
    tmp_path: Path, mock_http: MockUpstream
) -> None:
    """FM-26: an upstream that never answers hangs the client forever, or is cut at the idle
    timeout instead of the response timeout."""
    mock_http.never_answer = True
    async with timeout_proxy(tmp_path) as proxy:
        conn = await RawConn.connect(proxy.port)
        try:
            started = time.monotonic()
            conn.send(get_bytes(mock_http.port))
            resp = await conn.response(timeout=10.0)
            elapsed = time.monotonic() - started
            assert_proxy_error(resp.status, resp.headers, resp.body, 502)
            assert 4.5 <= elapsed <= 7.0, elapsed
            assert len(mock_http.requests) == 1
            await eventually(lambda: proxy.active_connections == 0, timeout=1.0)
        finally:
            conn.close()


async def test_risk_fm27_body_stall_uses_idle_timeout(tmp_path: Path) -> None:
    """FM-27: the long response wait leaks into body reads, so a stalled body holds the
    connection for minutes."""
    async with timeout_proxy(tmp_path) as proxy:
        await assert_body_stall_closes(proxy)
