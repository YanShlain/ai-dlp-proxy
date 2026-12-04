"""Oversized bodies: `on_oversize: pass` (the default) forwards them unscanned and logs an error.

`on_oversize: reject` keeps the 413 (the locked tests run with it). The limit here is 1024 bytes.
"""

from __future__ import annotations

import gzip
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from app.config import Config
from app.server import ProxyServer
from tests.helpers import MockUpstream, RawConn, log_events, request_bytes

TEXT = [("Content-Type", "text/plain")]
EMAIL = b"mail jane.doe@example.com "


def _config(tmp_path: Path, on_oversize: str | None) -> Config:
    data: dict[str, object] = {
        "listen_port": 0,
        "ai_hosts": ["127.0.0.1"],  # the mock upstream is an AI host: inspected (FR-25)
        "policy": {"email": "redact", "ssn": "block"},
        "max_body_bytes": 1024,
        "shutdown_grace_seconds": 1,
        "ca_dir": str(tmp_path / "ca"),
    }
    if on_oversize is not None:
        data["on_oversize"] = on_oversize
    return Config.model_validate(data)


@pytest_asyncio.fixture
async def passing(tmp_path: Path) -> AsyncIterator[ProxyServer]:
    server = ProxyServer(_config(tmp_path, None))  # the default
    await server.start()
    yield server
    await server.stop()


async def _send(server: ProxyServer, data: bytes) -> tuple[int, bytes]:
    conn = await RawConn.connect(server.port)
    try:
        conn.send(data)
        resp = await conn.response()
        return resp.status, resp.body
    finally:
        conn.close()


def _chunk(data: bytes) -> bytes:
    return b"%x\r\n" % len(data) + data + b"\r\n"


def _skipped(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    return [e for e in log_events(caplog) if e.get("event") == "oversize_skipped"]


async def test_declared_length_over_limit_is_forwarded_unscanned(
    passing: ProxyServer, mock_http: MockUpstream, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    host = f"127.0.0.1:{mock_http.port}"
    body = EMAIL + b"z" * 5000
    status, _ = await _send(passing, request_bytes("POST", f"http://{host}/", host, TEXT, body))
    assert status == 200
    assert mock_http.requests[0].body == body  # untouched: the email was not redacted
    assert mock_http.requests[0].header_values("content-length") == [str(len(body))]
    assert _skipped(caplog)[0]["reason"] == "declared_length"
    assert "jane.doe" not in json.dumps(log_events(caplog))


async def test_chunked_body_over_limit_is_forwarded_unscanned(
    passing: ProxyServer, mock_http: MockUpstream, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    host = f"127.0.0.1:{mock_http.port}"
    parts = [EMAIL + b"a" * 600, b"b" * 600, b"c" * 300]
    head = request_bytes("POST", f"http://{host}/", host, [*TEXT, ("Transfer-Encoding", "chunked")])
    status, _ = await _send(passing, head + b"".join(map(_chunk, parts)) + b"0\r\n\r\n")
    assert status == 200
    assert mock_http.requests[0].body == b"".join(parts)
    assert _skipped(caplog)[0]["reason"] == "chunked"


async def test_gzip_that_expands_over_limit_is_forwarded_as_sent(
    passing: ProxyServer, mock_http: MockUpstream, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    host = f"127.0.0.1:{mock_http.port}"
    packed = gzip.compress(EMAIL + b"\0" * 20_000)
    assert len(packed) < 1024
    headers = [*TEXT, ("Content-Encoding", "gzip")]
    status, _ = await _send(
        passing, request_bytes("POST", f"http://{host}/", host, headers, packed)
    )
    assert status == 200
    assert mock_http.requests[0].body == packed  # still compressed, not scanned
    assert mock_http.requests[0].header_values("content-encoding") == ["gzip"]
    assert _skipped(caplog)[0]["reason"] == "decoded_size"


async def test_gzip_size_trailer_is_a_shortcut_that_skips_decompression(
    passing: ProxyServer, mock_http: MockUpstream, caplog: pytest.LogCaptureFixture
) -> None:
    """The last 4 gzip bytes hold the original size, so a claim over the limit is enough."""
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    host = f"127.0.0.1:{mock_http.port}"
    small = bytearray(gzip.compress(EMAIL))
    small[-4:] = (50_000).to_bytes(4, "little")  # a faked size
    headers = [*TEXT, ("Content-Encoding", "gzip")]
    status, _ = await _send(
        passing, request_bytes("POST", f"http://{host}/", host, headers, bytes(small))
    )
    assert status == 200
    assert mock_http.requests[0].body == bytes(small)
    assert _skipped(caplog)[0]["reason"] == "decoded_size"


async def test_body_within_limit_is_still_scanned(
    passing: ProxyServer, mock_http: MockUpstream, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    host = f"127.0.0.1:{mock_http.port}"
    status, _ = await _send(
        passing, request_bytes("POST", f"http://{host}/", host, TEXT, EMAIL + b"x" * 100)
    )
    assert status == 200
    assert b"[REDACTED_EMAIL]" in mock_http.requests[0].body
    assert _skipped(caplog) == []


async def test_next_request_on_the_same_connection_still_works(
    passing: ProxyServer, mock_http: MockUpstream
) -> None:
    host = f"127.0.0.1:{mock_http.port}"
    big = request_bytes("POST", f"http://{host}/", host, TEXT, b"z" * 3000)
    chunked = request_bytes(
        "POST", f"http://{host}/", host, [*TEXT, ("Transfer-Encoding", "chunked")]
    ) + _chunk(b"y" * 2000) + b"0\r\n\r\n"
    small = request_bytes("POST", f"http://{host}/", host, TEXT, b"hello")
    conn = await RawConn.connect(passing.port)
    try:
        for data in (big, chunked, small):
            conn.send(data)
            assert (await conn.response()).status == 200
    finally:
        conn.close()
    assert [r.body for r in mock_http.requests] == [b"z" * 3000, b"y" * 2000, b"hello"]


async def test_reject_setting_keeps_the_413(tmp_path: Path, mock_http: MockUpstream) -> None:
    server = ProxyServer(_config(tmp_path, "reject"))
    await server.start()
    try:
        host = f"127.0.0.1:{mock_http.port}"
        status, _ = await _send(
            server, request_bytes("POST", f"http://{host}/", host, TEXT, b"z" * 3000)
        )
    finally:
        await server.stop()
    assert status == 413
    assert mock_http.requests == []


def test_default_is_pass_and_unknown_value_is_a_config_error(tmp_path: Path) -> None:
    assert _config(tmp_path, None).on_oversize == "pass"
    with pytest.raises(ValueError):
        _config(tmp_path, "ignore")
