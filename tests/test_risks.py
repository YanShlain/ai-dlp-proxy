"""One test per failure mode in design.md (FM-12 lives in test_detectors.py)."""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import time
import zlib

import httpx
import pytest
from cryptography import x509

import app.scan as scan_module
from app.scan import ScanOutcome
from app.server import ProxyServer
from tests.conftest import ProxyHarness, proxied_client
from tests.helpers import (
    MockUpstream,
    Pki,
    RawConn,
    all_log_text,
    assert_proxy_error,
    client_context,
    closed_port,
    eventually,
    log_events,
    request_bytes,
)

TEXT = [("Content-Type", "text/plain")]


def has_event(caplog: pytest.LogCaptureFixture, name: str) -> bool:
    return any(e.get("event") == name for e in log_events(caplog))


async def test_risk_fm1_inspection_crash_fails_open(
    proxies: ProxyHarness,
    mock_http: MockUpstream,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """FM-1: inspection code crashes, so the request fails open."""
    caplog.set_level(logging.DEBUG, logger="dlp_proxy")

    def boom(body: bytes, content_type: str | None, redact_types: frozenset[str]) -> ScanOutcome:
        raise RuntimeError("boom jane@example.com")

    monkeypatch.setattr(scan_module, "inspect_body", boom)
    server = await proxies.start()
    body = b'{"m":"jane@example.com"}'
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/",
            content=body,
            headers={"Content-Type": "application/json"},
        )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    assert mock_http.requests[0].body == body
    await eventually(lambda: has_event(caplog, "inspection_error"))
    errors = [e for e in log_events(caplog) if e.get("event") == "inspection_error"]
    assert errors[0]["error"] == "RuntimeError"
    text = all_log_text(caplog)
    assert "jane@example.com" not in text
    assert "boom" not in text


async def test_risk_fm2_declared_length_over_limit_rejected_before_body(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-2: declared body over the limit, with Expect: 100-continue and only the head sent."""
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    conn = await RawConn.connect(server.port)
    try:
        conn.send(
            request_bytes(
                "POST",
                f"http://{host}/",
                host,
                [*TEXT, ("Content-Length", "1025"), ("Expect", "100-continue")],
            )
        )
        first = await conn.response(timeout=2)
        assert first.status != 100
        assert_proxy_error(first.status, first.headers, first.body, 413)
        await conn.wait_closed()
    finally:
        conn.close()
    assert mock_http.requests == []


async def test_risk_fm3_chunked_body_grows_past_limit(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-3: a chunked POST of chunks totalling 1025 bytes (limit 1024)."""
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    head = request_bytes("POST", f"http://{host}/", host, [*TEXT, ("Transfer-Encoding", "chunked")])
    # 512 + 512 bytes, then the header of a 1-byte chunk: the sum is checked at each chunk header.
    chunks = (b"200\r\n" + b"a" * 512 + b"\r\n") * 2 + b"1\r\n"
    conn = await RawConn.connect(server.port)
    try:
        conn.send(head + chunks)
        resp = await conn.response()
        assert_proxy_error(resp.status, resp.headers, resp.body, 413)
    finally:
        conn.close()
    assert mock_http.requests == []


def gzip_of_zeros(count: int) -> bytes:
    comp = zlib.compressobj(9, zlib.DEFLATED, 31)
    block = bytes(1 << 20)
    parts: list[bytes] = []
    remaining = count
    while remaining > 0:
        n = min(remaining, len(block))
        parts.append(comp.compress(block[:n]))
        remaining -= n
    parts.append(comp.flush())
    return b"".join(parts)


async def test_risk_fm4_gzip_bomb_gets_413(proxies: ProxyHarness, mock_http: MockUpstream) -> None:
    """FM-4: gzip bomb (1025 zeros at limit 1024; 50 MB of zeros at the default 10 MiB)."""
    small_bomb = gzip.compress(bytes(1025))
    big_bomb = gzip_of_zeros(50_000_000)
    assert len(small_bomb) < 100
    host = f"127.0.0.1:{mock_http.port}"
    for limit, bomb in ((1024, small_bomb), (10_485_760, big_bomb)):
        server = await proxies.start(max_body_bytes=limit)
        conn = await RawConn.connect(server.port)
        try:
            started = time.perf_counter()
            conn.send(
                request_bytes(
                    "POST",
                    f"http://{host}/",
                    host,
                    [*TEXT, ("Content-Encoding", "gzip")],
                    bomb,
                )
            )
            resp = await conn.response(timeout=5)
            assert time.perf_counter() - started < 5
            assert_proxy_error(resp.status, resp.headers, resp.body, 413)
        finally:
            conn.close()
    assert mock_http.requests == []


async def test_risk_fm5_upstream_unreachable_gets_502(proxies: ProxyHarness) -> None:
    """FM-5: upstream unreachable on plain HTTP (POST to a closed port)."""
    server = await proxies.start()
    host = f"127.0.0.1:{closed_port()}"
    conn = await RawConn.connect(server.port)
    try:
        conn.send(request_bytes("POST", f"http://{host}/", host, TEXT, b"hello"))
        resp = await conn.response(timeout=5)
        assert_proxy_error(resp.status, resp.headers, resp.body, 502)
        await conn.wait_closed()
    finally:
        conn.close()
    await eventually(lambda: server.active_connections == 0, timeout=1)


async def test_risk_fm6_upstream_tls_failure_gets_502(
    proxies: ProxyHarness,
    mock_https: MockUpstream,
    mock_http: MockUpstream,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """FM-6: upstream TLS handshake fails on the MITM path (system trust store only)."""
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    server = await proxies.start(trust_test_ca=False)
    async with proxied_client(server, verify=client_context(server.ca.cert_path)) as client:
        resp = await client.post(
            f"https://localhost:{mock_https.port}/", content=b"hi", headers=dict(TEXT)
        )
    assert_proxy_error(resp.status_code, list(resp.headers.items()), resp.content, 502)
    assert mock_https.requests == []
    await eventually(lambda: has_event(caplog, "upstream_error"))
    async with proxied_client(server) as client:
        again = await client.post(
            f"http://127.0.0.1:{mock_http.port}/", content=b"hi", headers=dict(TEXT)
        )
    assert again.status_code == 200


async def test_risk_fm7_client_distrusts_proxy_ca(
    proxies: ProxyHarness,
    mock_https: MockUpstream,
    pki: Pki,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """FM-7: client does not trust the proxy CA (trusts only the test CA) on a MITM host."""
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    server = await proxies.start()
    url = f"https://localhost:{mock_https.port}/"
    async with proxied_client(server, verify=client_context(pki.ca_cert)) as client:
        with pytest.raises(httpx.ConnectError):
            await client.post(url, content=b"hi", headers=dict(TEXT))
    await eventually(lambda: has_event(caplog, "client_tls_error"))
    await eventually(lambda: server.active_connections == 0, timeout=1)
    async with proxied_client(server, verify=client_context(server.ca.cert_path)) as client:
        resp = await client.post(url, content=b"hi", headers=dict(TEXT))
    assert resp.status_code == 200


async def test_risk_fm8_no_sensitive_values_in_logs(
    proxies: ProxyHarness, mock_http: MockUpstream, caplog: pytest.LogCaptureFixture
) -> None:
    """FM-8: sensitive values in logs, sent under redact, block and log at DEBUG."""
    caplog.set_level(logging.DEBUG, logger="dlp_proxy")
    body = b"jane.doe@example.com 123-45-6789"
    statuses: list[int] = []
    for action in ("redact", "block", "log"):
        server = await proxies.start(policy={"email": action, "ssn": action})
        async with proxied_client(server) as client:
            resp = await client.post(
                f"http://127.0.0.1:{mock_http.port}/", content=body, headers=dict(TEXT)
            )
        statuses.append(resp.status_code)
    assert statuses == [200, 403, 200]
    await eventually(
        lambda: len([e for e in log_events(caplog) if e.get("event") == "request"]) == 3
    )
    text = all_log_text(caplog)
    for secret in ("jane.doe@example.com", "jane.doe", "123-45-6789"):
        assert secret not in text
    assert "j***@example.com" in text
    assert "***-**-6789" in text


async def test_risk_fm9_block_response_has_no_values(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-9: block response leaks the values (email on block)."""
    server = await proxies.start(policy={"email": "block", "ssn": "redact"})
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/",
            content=b'{"m":"write to jane@example.com"}',
            headers={"Content-Type": "application/json"},
        )
    assert resp.status_code == 403
    assert b"jane" not in resp.content
    assert resp.json()["error"]["data_types"] == ["email"]
    assert mock_http.requests == []


@pytest.mark.parametrize(
    "framing",
    [
        [("Content-Length", "5"), ("Transfer-Encoding", "chunked")],
        [("Content-Length", "5"), ("Content-Length", "6")],
    ],
    ids=["cl-and-te", "two-content-lengths"],
)
async def test_risk_fm10_conflicting_framing_rejected(
    proxies: ProxyHarness, mock_http: MockUpstream, framing: list[tuple[str, str]]
) -> None:
    """FM-10: request smuggling with conflicting framing (CL+TE, or two differing CLs)."""
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    conn = await RawConn.connect(server.port)
    try:
        conn.send(request_bytes("POST", f"http://{host}/", host, [*TEXT, *framing]))
        resp = await conn.response()
        assert_proxy_error(resp.status, resp.headers, resp.body, 400)
    finally:
        conn.close()
    assert mock_http.requests == []


async def test_risk_fm11_oversized_head_gets_431(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-11: oversized request head (one header value of 70 000 bytes)."""
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    conn = await RawConn.connect(server.port)
    try:
        conn.send(request_bytes("GET", f"http://{host}/", host, [("X-Big", "b" * 70_000)]))
        resp = await conn.response()
        assert_proxy_error(resp.status, resp.headers, resp.body, 431)
        await conn.wait_closed()
    finally:
        conn.close()
    assert mock_http.requests == []
    async with proxied_client(server) as client:
        again = await client.get(f"http://{host}/")
    assert again.status_code == 200


async def test_risk_fm13_concurrent_first_use_of_leaf_cert(
    proxies: ProxyHarness, mock_https: MockUpstream
) -> None:
    """FM-13: 10 clients at once open MITM connections to a host with no cached cert."""
    server = await proxies.start()
    authority = f"localhost:{mock_https.port}"

    async def one() -> tuple[int, int]:
        conn = await RawConn.connect(server.port)
        try:
            conn.send(request_bytes("CONNECT", authority, authority))
            assert (await conn.response(connect=True)).status == 200
            tls = await conn.start_tls(client_context(server.ca.cert_path), "localhost")
            der = tls.getpeercert(binary_form=True)
            assert der is not None
            conn.send(request_bytes("GET", "/", authority))
            resp = await conn.response()
            return resp.status, x509.load_der_x509_certificate(der).serial_number
        finally:
            conn.close()

    results = await asyncio.gather(*(one() for _ in range(10)))
    assert [status for status, _ in results] == [200] * 10
    assert len({serial for _, serial in results}) == 1


async def test_risk_fm14_graceful_shutdown_with_requests_in_flight(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-14: shutdown with requests in flight (slow mock, then a mock that never answers)."""
    url = f"http://127.0.0.1:{mock_http.port}/"

    async def timed_stop(target: ProxyServer) -> float:
        started = time.perf_counter()
        await proxies.stop(target)
        return time.perf_counter() - started

    # Case 1: the in-flight request finishes, new connections are refused.
    server = await proxies.start()
    mock_http.delay = 1.0
    async with proxied_client(server) as client:
        pending = asyncio.create_task(client.post(url, content=b"hi", headers=dict(TEXT)))
        await eventually(lambda: len(mock_http.requests) == 1)
        # design.md FM-14: stop() begins 0.2 s after the request starts (mock answers at 1 s).
        await asyncio.sleep(0.2)
        stopping = asyncio.create_task(timed_stop(server))
        await asyncio.sleep(0.05)
        with pytest.raises(ConnectionRefusedError):
            await asyncio.wait_for(RawConn.connect(server.port), 5)
        resp = await pending
        assert resp.status_code == 200
        assert await stopping < 2.0

    # Case 2: the upstream never answers; stop() still returns after the grace period.
    mock_http.delay = 0.0
    mock_http.never_answer = True
    server = await proxies.start()
    async with proxied_client(server) as client:
        pending = asyncio.create_task(client.post(url, content=b"hi", headers=dict(TEXT)))
        await eventually(lambda: len(mock_http.requests) == 2)
        assert await timed_stop(server) < 2.5
        done, _ = await asyncio.wait({pending}, timeout=1)
        assert pending in done
        if pending.exception() is None:
            assert pending.result().status_code != 200
    assert server.active_connections == 0


async def test_risk_fm15_content_length_updated_after_redaction(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-15: stale Content-Length after redaction (text/plain `mail a@b.io`)."""
    server = await proxies.start()
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/", content=b"mail a@b.io", headers=dict(TEXT)
        )
    assert resp.status_code == 200
    [req] = mock_http.requests
    assert req.body == b"mail [REDACTED_EMAIL]"
    assert req.header_values("Content-Length") == ["21"]


async def test_risk_fm16_unsupported_content_encoding_gets_415(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-16: unsupported content encoding (Content-Encoding: br)."""
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    conn = await RawConn.connect(server.port)
    try:
        conn.send(
            request_bytes(
                "POST", f"http://{host}/", host, [*TEXT, ("Content-Encoding", "br")], b"abcd"
            )
        )
        resp = await conn.response()
        assert_proxy_error(resp.status, resp.headers, resp.body, 415)
    finally:
        conn.close()
    assert mock_http.requests == []


async def test_risk_fm17_streaming_response_not_buffered(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-17: streaming (chunked SSE) response buffered by the proxy."""
    server = await proxies.start()
    mock_http.sse = True
    received = b""
    first_at: float | None = None
    async with proxied_client(server) as client:
        started = time.perf_counter()
        async with client.stream("GET", f"http://127.0.0.1:{mock_http.port}/events") as resp:
            assert resp.status_code == 200
            async for chunk in resp.aiter_raw():
                received += chunk
                if first_at is None and MockUpstream.SSE_FIRST in received:
                    first_at = time.perf_counter()
    assert first_at is not None
    assert first_at - started < 1.0
    assert received == MockUpstream.SSE_FIRST + MockUpstream.SSE_SECOND


async def test_risk_fm18_escaped_values_are_detected(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-18: escaped value bypasses the detector (JSON \\u escapes in email and SSN)."""
    server = await proxies.start()
    body = b'{"m":"jane\\u0040example.com","n":"123\\u002d45\\u002d6789"}'
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/",
            content=body,
            headers={"Content-Type": "application/json"},
        )
    assert resp.status_code == 200
    assert json.loads(mock_http.requests[0].body) == {
        "m": "[REDACTED_EMAIL]",
        "n": "[REDACTED_SSN]",
    }
