"""Version 4: plain HTTP is inspected only for hosts in `ai_hosts` (FR-2); plain HTTP to any other
host is forwarded untouched (FR-25).

Scenarios 65-84 and FM-28..FM-33 in design.md. Every proxy here uses the "split config": the
default test config with `ai_hosts: ["localhost"]`. The same mock is the non-AI target at
`http://127.0.0.1:<mock>/` and the AI target at `http://localhost:<mock>/`.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest

import app.scan as scan_module
from app.scan import ScanOutcome
from tests.conftest import ProxyHarness, proxied_client
from tests.helpers import (
    OK_BODY,
    MockUpstream,
    Pki,
    RawConn,
    RawResponse,
    assert_proxy_error,
    client_context,
    eventually,
    log_events,
    raw_exchange,
    request_bytes,
)

SPLIT = ["localhost"]
BODY = b'{"messages":[{"role":"user","content":"mail jane@example.com ssn 123-45-6789"}]}'
TEXT = b"mail jane@example.com ssn 123-45-6789"
REDACTED_TEXT = b"mail [REDACTED_EMAIL] ssn [REDACTED_SSN]"
EMAIL_BLOCK = {"email": "block", "ssn": "redact"}
PLAIN = [("Content-Type", "text/plain")]
TWO_CONTENT_TYPES = [("Content-Type", "application/json"), ("Content-Type", "text/plain")]
BR_BODY = b"\x00\x01not brotli"
STEP = 2.0  # seconds allowed per request (design.md Performance SLA)


# --------------------------------------------------------------------------- helpers


def non_ai(mock: MockUpstream) -> str:
    return f"127.0.0.1:{mock.port}"


def ai(mock: MockUpstream) -> str:
    return f"localhost:{mock.port}"


def post(
    authority: str,
    body: bytes,
    headers: list[tuple[str, str]] | None = None,
    host: str | None = None,
    path: str = "/",
) -> bytes:
    """A raw absolute-form POST with Content-Length; the Host header defaults to `authority`."""
    return request_bytes("POST", f"http://{authority}{path}", host or authority, headers, body)


async def send(proxy_port: int, data: bytes) -> RawResponse:
    return await raw_exchange(proxy_port, data, timeout=STEP)


def events(caplog: pytest.LogCaptureFixture, name: str) -> list[dict[str, Any]]:
    return [e for e in log_events(caplog) if e.get("event") == name]


def request_events(caplog: pytest.LogCaptureFixture, host: str) -> list[dict[str, Any]]:
    return [e for e in events(caplog, "request") if e.get("host") == host]


def oversize_body() -> bytes:
    """1025 bytes of text/plain with an email (limit 1024)."""
    start = b"mail jane@example.com "
    return start + b"a" * (1025 - len(start))


async def host_header_case(proxies: ProxyHarness, mock: MockUpstream) -> None:
    """Scenario 75 / FM-32: the absolute-URI host decides, never the Host header."""
    server = await proxies.start(policy=EMAIL_BLOCK, ai_hosts=SPLIT)
    # Case 1: AI URI host, non-AI Host header: inspected and blocked
    blocked = await send(server.port, post(ai(mock), TEXT, PLAIN, host="example.org"))
    assert blocked.status == 403, blocked.body
    assert blocked.json()["error"]["type"] == "blocked_by_dlp"
    assert mock.requests == []
    # Case 2: non-AI URI host, AI Host header: forwarded untouched with the client's Host
    passed = await send(server.port, post(non_ai(mock), TEXT, PLAIN, host=ai(mock)))
    assert passed.status == 200, passed.body
    [rec] = mock.requests
    assert rec.body == TEXT
    assert rec.header_values("Host") == [ai(mock)], rec.headers


# --------------------------------------------------------------------------- examples


async def test_example_non_ai_plain_http_forwarded_untouched(
    proxies: ProxyHarness, mock_http: MockUpstream, caplog: pytest.LogCaptureFixture
) -> None:
    # Given the split config with email on block and ssn on redact
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    server = await proxies.start(policy=EMAIL_BLOCK, ai_hosts=SPLIT)
    # When the client POSTs BODY as application/json to the non-AI URL
    async with proxied_client(server, timeout=STEP) as client:
        resp = await client.post(
            f"http://{non_ai(mock_http)}/v1/messages",
            content=BODY,
            headers={"Content-Type": "application/json"},
        )
    # Then it gets the mock's 200, the mock got BODY byte for byte with its own length,
    # and one request log line says passthrough with no types
    assert resp.status_code == 200
    assert resp.content == OK_BODY
    [rec] = mock_http.requests
    assert rec.body == BODY
    assert rec.header_values("Content-Length") == [str(len(BODY))]
    await eventually(lambda: bool(request_events(caplog, "127.0.0.1")))
    [event] = request_events(caplog, "127.0.0.1")
    assert event["action"] == "passthrough"
    assert event["types"] == {}
    assert event["hints"] == {}
    assert event["method"] == "POST"
    assert event["status"] == 200


async def test_example_ai_plain_http_still_blocked(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the split config with email on block and ssn on redact
    server = await proxies.start(policy=EMAIL_BLOCK, ai_hosts=SPLIT)
    # When the same request goes to the AI URL
    resp = await send(
        server.port, post(ai(mock_http), BODY, [("Content-Type", "application/json")])
    )
    # Then the client gets 403 blocked_by_dlp listing both types and the mock gets nothing
    assert resp.status == 403, resp.body
    error = resp.json()["error"]
    assert error["type"] == "blocked_by_dlp"
    assert error["data_types"] == ["email", "ssn"]
    assert mock_http.requests == []


async def test_example_text_redacted_for_ai_host_only(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the split config with both types on redact
    server = await proxies.start(ai_hosts=SPLIT)
    # When TEXT is POSTed as text/plain to the AI URL, then to the non-AI URL
    first = await send(server.port, post(ai(mock_http), TEXT, PLAIN))
    second = await send(server.port, post(non_ai(mock_http), TEXT, PLAIN))
    # Then the AI copy is redacted and the non-AI copy arrives unchanged
    assert (first.status, second.status) == (200, 200)
    assert [r.body for r in mock_http.requests] == [REDACTED_TEXT, TEXT]


async def test_example_gzip_body_forwarded_compressed_to_non_ai_host(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the split config with email on block
    server = await proxies.start(policy=EMAIL_BLOCK, ai_hosts=SPLIT)
    compressed = gzip.compress(TEXT)
    # When a gzip-compressed TEXT is POSTed with Content-Encoding: gzip to the non-AI URL
    resp = await send(
        server.port,
        post(non_ai(mock_http), compressed, [*PLAIN, ("Content-Encoding", "gzip")]),
    )
    # Then it gets 200 and the mock gets the same compressed bytes and the encoding header
    assert resp.status == 200, resp.body
    [rec] = mock_http.requests
    assert rec.body == compressed
    assert rec.header_values("Content-Encoding") == ["gzip"]


# --------------------------------------------------------------------------- boundaries


async def test_edge_empty_bodies_to_non_ai_host(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the split config
    server = await proxies.start(ai_hosts=SPLIT)
    authority = non_ai(mock_http)
    # When a GET with no body and a POST with Content-Length: 0 go to the non-AI URL
    got = await send(server.port, request_bytes("GET", f"http://{authority}/", authority))
    posted = await send(server.port, post(authority, b""))
    # Then the GET has no framing headers and the POST keeps Content-Length: 0 and no body
    assert (got.status, posted.status) == (200, 200)
    get_rec, post_rec = mock_http.requests
    assert not get_rec.has_header("Content-Length"), get_rec.headers
    assert not get_rec.has_header("Transfer-Encoding"), get_rec.headers
    assert post_rec.header_values("Content-Length") == ["0"], post_rec.headers
    assert post_rec.body == b""


async def test_edge_body_size_limit_applies_to_ai_host_only(
    proxies: ProxyHarness, mock_http: MockUpstream, caplog: pytest.LogCaptureFixture
) -> None:
    # Given the split config with max_body_bytes 1024 and on_oversize reject
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    server = await proxies.start(max_body_bytes=1024, ai_hosts=SPLIT)
    body = oversize_body()

    async def chunks() -> AsyncIterator[bytes]:
        yield body[:500]
        yield body[500:]

    # When 1025 bytes go to the non-AI URL with Content-Length, then chunked
    async with proxied_client(server, timeout=STEP) as client:
        url = f"http://{non_ai(mock_http)}/"
        sized = await client.post(url, content=body, headers=dict(PLAIN))
        streamed = await client.post(url, content=chunks(), headers=dict(PLAIN))
    # Then both get 200: the first arrives with its length, the second stays chunked
    assert (sized.status_code, streamed.status_code) == (200, 200)
    sized_rec, streamed_rec = mock_http.requests
    assert sized_rec.body == body
    assert sized_rec.header_values("Content-Length") == ["1025"]
    assert streamed_rec.body == body
    assert [v.lower() for v in streamed_rec.header_values("Transfer-Encoding")] == ["chunked"]
    assert not streamed_rec.has_header("Content-Length"), streamed_rec.headers
    # And the same 1025 bytes to the AI URL get 413 and the mock gets nothing more
    resp = await send(server.port, post(ai(mock_http), body, PLAIN))
    assert_proxy_error(resp.status, resp.headers, resp.body, 413)
    assert len(mock_http.requests) == 2
    assert events(caplog, "oversize_skipped") == []


async def test_edge_content_type_lines_forwarded_for_non_ai_host(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the split config
    server = await proxies.start(ai_hosts=SPLIT)
    body = b"mail a@b.io"
    # When two Content-Type lines, then one comma-joined line, go to the non-AI URL
    two = await send(server.port, post(non_ai(mock_http), body, TWO_CONTENT_TYPES))
    joined = await send(
        server.port,
        post(non_ai(mock_http), body, [("Content-Type", "application/json, text/plain")]),
    )
    # Then both get 200 and the mock gets the lines as sent, in order, and the body unchanged
    assert (two.status, joined.status) == (200, 200)
    two_rec, joined_rec = mock_http.requests
    assert two_rec.header_values("Content-Type") == ["application/json", "text/plain"]
    assert joined_rec.header_values("Content-Type") == ["application/json, text/plain"]
    assert two_rec.body == body
    assert joined_rec.body == body
    # And the two-line request to the AI URL gets 400 and sends nothing
    resp = await send(server.port, post(ai(mock_http), body, TWO_CONTENT_TYPES))
    assert_proxy_error(resp.status, resp.headers, resp.body, 400)
    assert len(mock_http.requests) == 2


async def test_edge_unknown_encoding_forwarded_for_non_ai_host(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the split config
    server = await proxies.start(ai_hosts=SPLIT)
    headers = [*PLAIN, ("Content-Encoding", "br")]
    # When a `br` body goes to the non-AI URL
    resp = await send(server.port, post(non_ai(mock_http), BR_BODY, headers))
    # Then it gets 200 and the mock gets the header and the bytes as sent
    assert resp.status == 200, resp.body
    [rec] = mock_http.requests
    assert rec.header_values("Content-Encoding") == ["br"]
    assert rec.body == BR_BODY
    # And the same to the AI URL gets 415 and sends nothing
    refused = await send(server.port, post(ai(mock_http), BR_BODY, headers))
    assert_proxy_error(refused.status, refused.headers, refused.body, 415)
    assert len(mock_http.requests) == 1


async def test_edge_expect_continue_for_non_ai_host(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the split config
    server = await proxies.start(ai_hosts=SPLIT)
    authority = non_ai(mock_http)
    head = request_bytes(
        "POST",
        f"http://{authority}/",
        authority,
        [*PLAIN, ("Content-Length", "11"), ("Expect", "100-continue")],
    )
    conn = await RawConn.connect(server.port)
    try:
        # When the client sends only the head with Expect: 100-continue
        conn.send(head)
        interim = await conn.response(timeout=STEP)
        # Then it reads 100 Continue, sends the body, and gets the 200
        assert interim.status == 100, interim.head
        conn.send(b"mail a@b.io")
        final = await conn.response(timeout=STEP)
        assert final.status == 200, final.body
    finally:
        conn.close()
    # And the mock got no Expect header and the body unchanged
    [rec] = mock_http.requests
    assert not rec.has_header("Expect"), rec.headers
    assert rec.body == b"mail a@b.io"


async def test_edge_ai_host_match_ignores_case_and_trailing_dot(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the split config with email on block
    server = await proxies.start(policy=EMAIL_BLOCK, ai_hosts=SPLIT)
    # When TEXT is POSTed to http://LOCALHOST.:<mock>/
    resp = await send(server.port, post(f"LOCALHOST.:{mock_http.port}", TEXT, PLAIN))
    # Then it is inspected like localhost and blocked
    assert resp.status == 403, resp.body
    assert resp.json()["error"]["type"] == "blocked_by_dlp"
    assert mock_http.requests == []


async def test_edge_host_header_does_not_decide(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the split config with email on block
    # When the Host header names the other host class than the URI
    # Then the URI host decides: AI URI is blocked, non-AI URI passes with its Host kept
    await host_header_case(proxies, mock_http)


async def test_edge_scanner_never_called_for_non_ai_host(
    proxies: ProxyHarness,
    mock_http: MockUpstream,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Given the split config and a scanner that always raises
    caplog.set_level(logging.DEBUG, logger="dlp_proxy")

    def boom(body: bytes, content_type: str | None, redact_types: frozenset[str]) -> ScanOutcome:
        raise RuntimeError("boom")

    monkeypatch.setattr(scan_module, "inspect_body", boom)
    server = await proxies.start(ai_hosts=SPLIT)
    # When TEXT is POSTed to the non-AI URL
    resp = await send(server.port, post(non_ai(mock_http), TEXT, PLAIN))
    # Then it gets 200 with the body unchanged and no inspection_error is logged
    assert resp.status == 200, resp.body
    assert mock_http.requests[0].body == TEXT
    await eventually(lambda: bool(request_events(caplog, "127.0.0.1")))
    assert events(caplog, "inspection_error") == []


async def test_edge_upgrade_refused_for_non_ai_host(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given the split config
    server = await proxies.start(ai_hosts=SPLIT)
    authority = non_ai(mock_http)
    # When a GET with Upgrade: websocket goes to the non-AI URL
    resp = await send(
        server.port,
        request_bytes(
            "GET",
            f"http://{authority}/",
            authority,
            [("Connection", "Upgrade"), ("Upgrade", "websocket")],
        ),
    )
    # Then it gets 501 and the mock gets nothing
    assert_proxy_error(resp.status, resp.headers, resp.body, 501)
    assert mock_http.requests == []


async def test_edge_connect_unchanged_under_split_config(
    proxies: ProxyHarness, mock_https: MockUpstream, pki: Pki
) -> None:
    # Given the split config (both on redact)
    server = await proxies.start(ai_hosts=SPLIT)
    # When TEXT goes over HTTPS to localhost (MITM) and to 127.0.0.1 (raw tunnel)
    async with proxied_client(
        server, verify=client_context(server.ca.cert_path), timeout=STEP
    ) as client:
        mitm = await client.post(
            f"https://localhost:{mock_https.port}/", content=TEXT, headers=dict(PLAIN)
        )
    async with proxied_client(server, verify=client_context(pki.ca_cert), timeout=STEP) as client:
        tunneled = await client.post(
            f"https://127.0.0.1:{mock_https.port}/", content=TEXT, headers=dict(PLAIN)
        )
    # Then the MITM copy is redacted and the tunneled copy (mock's own cert) is unchanged
    assert (mitm.status_code, tunneled.status_code) == (200, 200)
    assert [r.body for r in mock_https.requests] == [REDACTED_TEXT, TEXT]


# --------------------------------------------------------------------------- performance


async def test_perf_large_non_ai_body_streams_within_budget(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """Scenario 70: a 3 MiB body to the non-AI URL gets 200 within 5 s, byte for byte."""
    server = await proxies.start(ai_hosts=SPLIT)
    body = bytes(range(256)) * (3 * 1024 * 1024 // 256)
    url = f"http://{non_ai(mock_http)}/"
    async with proxied_client(server, timeout=10.0) as client:
        warm = await client.post(url, content=b"warm-up", headers=dict(PLAIN))
        assert warm.status_code == 200
        started = time.perf_counter()
        resp = await client.post(url, content=body, headers=dict(PLAIN))
        elapsed = time.perf_counter() - started
    assert resp.status_code == 200
    assert elapsed < 5.0, elapsed
    assert mock_http.requests[1].body == body


# --------------------------------------------------------------------------- risks


async def test_risk_fm28_non_ai_plain_http_is_not_inspected(
    proxies: ProxyHarness,
    mock_http: MockUpstream,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """FM-28: plain HTTP to a non-AI host is still inspected: blocked, redacted or scanned."""
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    real = scan_module.inspect_body
    calls: list[int] = []

    def counted(
        body: bytes, content_type: str | None, redact_types: frozenset[str]
    ) -> ScanOutcome:
        calls.append(1)
        return real(body, content_type, redact_types)

    monkeypatch.setattr(scan_module, "inspect_body", counted)
    server = await proxies.start(policy=EMAIL_BLOCK, ai_hosts=SPLIT)
    sent = [(TEXT, "text/plain"), (BODY, "application/json")]
    for body, content_type in sent:
        resp = await send(
            server.port, post(non_ai(mock_http), body, [("Content-Type", content_type)])
        )
        assert resp.status == 200, resp.body
    assert [r.body for r in mock_http.requests] == [TEXT, BODY]
    for rec, (body, _) in zip(mock_http.requests, sent, strict=True):
        assert rec.header_values("Content-Length") == [str(len(body))]
    assert calls == []
    await eventually(lambda: len(request_events(caplog, "127.0.0.1")) == 2)
    for event in request_events(caplog, "127.0.0.1"):
        assert event["action"] == "passthrough"
        assert event["types"] == {}

    blocked = await send(server.port, post(ai(mock_http), TEXT, PLAIN))
    assert blocked.status == 403, blocked.body
    error = blocked.json()["error"]
    assert error["type"] == "blocked_by_dlp"
    assert error["data_types"] == ["email", "ssn"]
    assert calls == [1]
    assert len(mock_http.requests) == 2


async def test_risk_fm29_inspection_rules_skip_non_ai_hosts(
    proxies: ProxyHarness, mock_http: MockUpstream, caplog: pytest.LogCaptureFixture
) -> None:
    """FM-29: an inspection-only rule (413, Content-Type 400, 415, gzip decode) rejects or
    changes a non-AI request."""
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    server = await proxies.start(policy=EMAIL_BLOCK, max_body_bytes=1024, ai_hosts=SPLIT)
    compressed = gzip.compress(TEXT)
    cases: list[tuple[bytes, list[tuple[str, str]]]] = [
        (oversize_body(), PLAIN),  # (a) over the limit
        (b"mail a@b.io", TWO_CONTENT_TYPES),  # (b) two Content-Type lines
        (BR_BODY, [*PLAIN, ("Content-Encoding", "br")]),  # (c) unknown encoding
        (compressed, [*PLAIN, ("Content-Encoding", "gzip")]),  # (d) gzip with an email
    ]
    for body, headers in cases:
        resp = await send(server.port, post(non_ai(mock_http), body, headers))
        assert resp.status == 200, (headers, resp.body)
    assert [r.body for r in mock_http.requests] == [body for body, _ in cases]
    recs = mock_http.requests
    assert recs[1].header_values("Content-Type") == ["application/json", "text/plain"]
    assert recs[2].header_values("Content-Encoding") == ["br"]
    assert recs[3].header_values("Content-Encoding") == ["gzip"]

    for (body, headers), status in zip(cases[:3], (413, 400, 415), strict=True):
        resp = await send(server.port, post(ai(mock_http), body, headers))
        assert_proxy_error(resp.status, resp.headers, resp.body, status)
    assert len(mock_http.requests) == 4
    assert events(caplog, "oversize_skipped") == []


class StreamingUpstream:
    """FM-30's raw upstream: reads the head and 5 body bytes, sets `first_bytes`, reads the rest
    (to `0\\r\\n\\r\\n` when chunked) and answers `200 ok` with Connection: close."""

    def __init__(self) -> None:
        self.first_bytes = asyncio.Event()
        self.body = b""
        self.port = 0
        self.tasks: set[asyncio.Task[Any]] = set()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self.tasks.add(task)
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            first = await reader.readexactly(5)
            self.first_bytes.set()
            if b"transfer-encoding: chunked" in head.lower():
                rest = await reader.readuntil(b"0\r\n\r\n")
            else:
                rest = await reader.readexactly(5)
            self.body = first + rest
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            await writer.drain()
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        finally:
            writer.close()


@contextlib.asynccontextmanager
async def streaming_upstream() -> AsyncIterator[StreamingUpstream]:
    upstream = StreamingUpstream()
    server = await asyncio.start_server(upstream.handle, "127.0.0.1", 0)
    upstream.port = server.sockets[0].getsockname()[1]
    try:
        yield upstream
    finally:
        server.close()
        for task in list(upstream.tasks):
            task.cancel()
        await asyncio.gather(*upstream.tasks, return_exceptions=True)


async def streamed_case(
    proxy_port: int, framing: tuple[str, str], first: bytes, rest: bytes
) -> bytes:
    """Send the head and `first`, wait for the upstream to see body bytes, then send `rest`."""
    async with streaming_upstream() as upstream:
        authority = f"127.0.0.1:{upstream.port}"
        conn = await RawConn.connect(proxy_port)
        try:
            conn.send(request_bytes("POST", f"http://{authority}/", authority, [framing]) + first)
            await asyncio.wait_for(upstream.first_bytes.wait(), STEP)
            conn.send(rest)
            resp = await conn.response(timeout=STEP)
            assert resp.status == 200, resp.body
            assert resp.body == b"ok"
        finally:
            conn.close()
        return upstream.body


async def test_risk_fm30_passthrough_body_is_streamed(proxies: ProxyHarness) -> None:
    """FM-30: the passthrough body is buffered instead of streamed, so the origin sees nothing
    until the client finishes."""
    server = await proxies.start(ai_hosts=SPLIT)
    sized = await streamed_case(server.port, ("Content-Length", "10"), b"12345", b"67890")
    assert sized == b"1234567890"
    chunked = await streamed_case(
        server.port,
        ("Transfer-Encoding", "chunked"),
        b"5\r\n12345\r\n",
        b"5\r\n67890\r\n0\r\n\r\n",
    )
    assert chunked == b"5\r\n12345\r\n5\r\n67890\r\n0\r\n\r\n"


async def test_risk_fm31_keep_alive_decides_per_request(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-31: after a passthrough request, the next request on the same connection is misframed
    or skips inspection."""
    server = await proxies.start(ai_hosts=SPLIT)
    na = non_ai(mock_http)
    requests = [
        post(na, b"mail a@b.io", path="/a"),
        request_bytes("POST", f"http://{na}/b", na, [("Transfer-Encoding", "chunked")])
        + b"5\r\nhello\r\n0\r\n\r\n",
        post(ai(mock_http), b"mail a@b.io", path="/c"),
    ]
    conn = await RawConn.connect(server.port)
    try:
        for data in requests:
            assert not conn.closed.is_set(), "connection closed between requests"
            conn.send(data)
            resp = await conn.response(timeout=STEP)
            assert resp.status == 200, resp.body
    finally:
        conn.close()
    recorded = [(r.target, r.body) for r in mock_http.requests]
    assert recorded == [
        ("/a", b"mail a@b.io"),
        ("/b", b"hello"),
        ("/c", b"mail [REDACTED_EMAIL]"),
    ]
    assert mock_http.requests[2].header_values("Content-Length") == ["21"]


async def test_risk_fm32_host_header_does_not_steer_inspection(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-32: the Host header steers the decision, so AI traffic is sent uninspected."""
    await host_header_case(proxies, mock_http)


async def test_risk_fm33_framing_checks_apply_to_non_ai_hosts(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-33: the passthrough path drops the framing checks, which opens request smuggling."""
    server = await proxies.start(ai_hosts=SPLIT)
    na = non_ai(mock_http)
    url = f"http://{na}/"
    chunked_body = b"5\r\nhello\r\n0\r\n\r\n"
    cases: list[tuple[bytes, int]] = [
        (
            request_bytes(
                "POST", url, na, [("Content-Length", "5"), ("Transfer-Encoding", "chunked")]
            )
            + chunked_body,
            400,
        ),
        (
            request_bytes("POST", url, na, [("Content-Length", "5"), ("Content-Length", "6")])
            + b"hello!",
            400,
        ),
        (
            request_bytes("POST", url, na, [("Transfer-Encoding", "gzip, chunked")])
            + chunked_body,
            400,
        ),
        (request_bytes("GET", url, na, [("Upgrade", "websocket")]), 501),
        (request_bytes("GET", url, na, [("X-Big", "a" * 70_000)]), 431),
    ]
    for data, status in cases:
        resp = await send(server.port, data)
        assert_proxy_error(resp.status, resp.headers, resp.body, status)
    assert mock_http.requests == []
