"""End to end through the proxy to the mock upstream: scenarios 3-7, 10-14, 16, 22-24, 32-34,
85-88, 91-97, 99 and FM-34..FM-37."""

from __future__ import annotations

import asyncio
import gzip
import json
import logging
import threading
import zlib
from collections.abc import AsyncIterator, Callable

import pytest
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID

import app.scan as scan_module
from app.scan import ScanOutcome
from app.server import ProxyServer
from tests.conftest import ProxyHarness, proxied_client
from tests.helpers import (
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

BODY = b'{"messages":[{"role":"user","content":"mail jane@example.com ssn 123-45-6789"}]}'
REDACTED_CONTENT = "mail [REDACTED_EMAIL] ssn [REDACTED_SSN]"
JSON = {"Content-Type": "application/json"}
TEXT = {"Content-Type": "text/plain"}


def content_of(body: bytes) -> object:
    return json.loads(body)["messages"][0]["content"]


def assert_single_content_length(headers: list[tuple[str, str]], body: bytes) -> None:
    lengths = [v for k, v in headers if k.lower() == "content-length"]
    assert lengths == [str(len(body))]
    assert not [k for k, _ in headers if k.lower() == "transfer-encoding"]


def request_event(caplog: pytest.LogCaptureFixture) -> dict[str, object]:
    events = [e for e in log_events(caplog) if e.get("event") == "request"]
    assert len(events) == 1, events
    return events[0]


async def test_example_plain_http_redacts_json_body(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given both types on redact
    server = await proxies.start()
    # When the client POSTs an absolute-form request through the proxy
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/v1/messages", content=BODY, headers=JSON
        )
    # Then it gets the mock's 200 and the mock got valid, redacted JSON with a right length
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    [req] = mock_http.requests
    assert (req.method, req.target) == ("POST", "/v1/messages")
    assert content_of(req.body) == REDACTED_CONTENT
    assert_single_content_length(req.headers, req.body)


async def test_example_block_returns_403_envelope_and_sends_nothing(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given ssn on block and email on redact
    server = await proxies.start(policy={"email": "redact", "ssn": "block"})
    # When the scenario-3 request is sent
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/v1/messages", content=BODY, headers=JSON
        )
    # Then the client gets the 403 envelope listing every type found, and the mock gets nothing
    assert resp.status_code == 403
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.headers["content-length"] == str(len(resp.content))
    assert resp.json() == {
        "type": "error",
        "error": {
            "type": "blocked_by_dlp",
            "message": (
                "Blocked by the DLP proxy: the request contains email, ssn. Your login is fine. "
                "Remove the data and clear the conversation (in Claude Code: /clear), because "
                "the history is resent with every message."
            ),
            "data_types": ["email", "ssn"],
        },
    }
    assert mock_http.requests == []


async def test_example_log_forwards_unchanged_and_logs_counts(
    proxies: ProxyHarness, mock_http: MockUpstream, caplog: pytest.LogCaptureFixture
) -> None:
    # Given both types on log
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    server = await proxies.start(policy={"email": "log", "ssn": "log"})
    # When the scenario-3 request is sent
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/v1/messages", content=BODY, headers=JSON
        )
    # Then the mock gets the body byte for byte and one log line reports action log with counts
    assert resp.status_code == 200
    assert mock_http.requests[0].body == BODY
    await eventually(lambda: any(e.get("event") == "request" for e in log_events(caplog)))
    event = request_event(caplog)
    assert event["action"] == "log"
    assert event["types"] == {"email": 1, "ssn": 1}
    assert event["host"] == "127.0.0.1"
    assert event["method"] == "POST"
    assert event["status"] == 200
    assert isinstance(event["duration_ms"], int | float)


async def test_example_mitm_https_redacts_for_ai_host(
    proxies: ProxyHarness, mock_https: MockUpstream
) -> None:
    # Given localhost in ai_hosts
    server = await proxies.start()
    # When a client trusting only the proxy CA POSTs over HTTPS through the proxy
    # (so the certificate it accepted was issued by that CA)
    async with proxied_client(server, verify=client_context(server.ca.cert_path)) as client:
        resp = await client.post(
            f"https://localhost:{mock_https.port}/v1/messages", content=BODY, headers=JSON
        )
    # Then the mock receives the redacted body over TLS
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
    [req] = mock_https.requests
    assert req.target == "/v1/messages"
    assert content_of(req.body) == REDACTED_CONTENT
    assert_single_content_length(req.headers, req.body)


async def test_api_mitm_leaf_certificate_is_issued_by_proxy_ca(
    proxies: ProxyHarness, mock_https: MockUpstream
) -> None:
    server = await proxies.start()
    ca = x509.load_pem_x509_certificate(server.ca.cert_path.read_bytes())
    conn = await RawConn.connect(server.port)
    try:
        conn.send(
            request_bytes("CONNECT", f"localhost:{mock_https.port}", f"localhost:{mock_https.port}")
        )
        established = await conn.response(connect=True)
        assert established.status == 200
        # RFC 9110 section 8.6: no Content-Length in a 2xx answer to CONNECT
        assert established.header("content-length") is None
        ctx = client_context(server.ca.cert_path)
        ctx.set_alpn_protocols(["h2", "http/1.1"])
        tls = await conn.start_tls(ctx, "localhost")
        assert tls.selected_alpn_protocol() == "http/1.1"
        der = tls.getpeercert(binary_form=True)
        assert der is not None
        leaf = x509.load_der_x509_certificate(der)
        assert leaf.issuer == ca.subject
        san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        assert "localhost" in san.get_values_for_type(x509.DNSName)
        eku = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        assert ExtendedKeyUsageOID.SERVER_AUTH in list(eku)
        assert not leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        aki = leaf.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value
        ski = ca.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
        assert aki.key_identifier == ski.digest
        conn.send(request_bytes("GET", "/", f"localhost:{mock_https.port}"))
        assert (await conn.response()).status == 200
    finally:
        conn.close()


async def test_example_non_ai_host_is_tunneled_untouched(
    proxies: ProxyHarness, mock_https: MockUpstream, pki: Pki
) -> None:
    # Given 127.0.0.1 not in ai_hosts
    server = await proxies.start(ai_hosts=["localhost"])
    body = b"mail jane@example.com"
    # When a client trusting only the test CA POSTs an email over HTTPS through the proxy
    async with proxied_client(server, verify=client_context(pki.ca_cert)) as client:
        resp = await client.post(
            f"https://127.0.0.1:{mock_https.port}/", content=body, headers=TEXT
        )
    # Then the handshake reached the mock's own certificate and the body is unchanged
    assert resp.status_code == 200
    assert mock_https.requests[0].body == body


async def test_example_unchanged_json_forwarded_byte_for_byte(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given a JSON body with no findings and unusual spacing
    server = await proxies.start()
    body = b'{ "a" : 1.10 , "b":"x" }'
    # When it is proxied
    async with proxied_client(server) as client:
        resp = await client.post(f"http://127.0.0.1:{mock_http.port}/", content=body, headers=JSON)
    # Then the mock receives exactly those bytes
    assert resp.status_code == 200
    assert mock_http.requests[0].body == body


async def test_example_json_key_redacted_through_proxy(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given an email used as a JSON key and email on redact
    server = await proxies.start()
    # When it is proxied
    async with proxied_client(server) as client:
        await client.post(
            f"http://127.0.0.1:{mock_http.port}/", content=b'{"jane@example.com":"x"}', headers=JSON
        )
    # Then the key is redacted
    assert mock_http.requests[0].body == b'{"[REDACTED_EMAIL]":"x"}'


async def test_example_chunked_request_forwarded_with_content_length(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given a chunked (streamed) JSON body with one email
    server = await proxies.start()

    async def chunks() -> AsyncIterator[bytes]:
        yield b'{"m":"mail '
        yield b'jane@example.com"}'

    # When it is proxied
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/", content=chunks(), headers=JSON
        )
    # Then the mock gets one Content-Length, no Transfer-Encoding, and the redacted body
    assert resp.status_code == 200
    [req] = mock_http.requests
    assert req.body == b'{"m":"mail [REDACTED_EMAIL]"}'
    assert_single_content_length(req.headers, req.body)


@pytest.mark.parametrize(
    ("encoding", "compress"),
    [("gzip", gzip.compress), ("deflate", zlib.compress)],
)
async def test_example_compressed_request_forwarded_decoded(
    proxies: ProxyHarness,
    mock_http: MockUpstream,
    encoding: str,
    compress: Callable[[bytes], bytes],
) -> None:
    # Given a gzip or deflate encoded JSON body with one email
    server = await proxies.start()
    raw = b'{"m":"mail jane@example.com"}'
    # When it is proxied
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/",
            content=compress(raw),
            headers={**JSON, "Content-Encoding": encoding},
        )
    # Then the mock gets the decompressed, redacted body without Content-Encoding
    assert resp.status_code == 200
    [req] = mock_http.requests
    assert req.body == b'{"m":"mail [REDACTED_EMAIL]"}'
    assert not req.has_header("Content-Encoding")
    assert_single_content_length(req.headers, req.body)


async def test_example_twenty_parallel_requests_all_succeed(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given 20 clients
    server = await proxies.start()
    # When each sends one redact request at the same time
    async with proxied_client(server) as client:
        responses = await asyncio.gather(
            *(
                client.post(
                    f"http://127.0.0.1:{mock_http.port}/",
                    content=f"hi user{i}@example.com".encode(),
                    headers=TEXT,
                )
                for i in range(20)
            )
        )
    # Then all 20 get 200 and the mock records 20 redacted bodies
    assert [r.status_code for r in responses] == [200] * 20
    assert sorted(r.body for r in mock_http.requests) == [b"hi [REDACTED_EMAIL]"] * 20


async def test_example_keep_alive_connection_carries_two_requests(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given one raw TCP client connection
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    conn = await RawConn.connect(server.port)
    try:
        # When it sends two requests one after the other
        # Then it reads two complete responses on the same connection
        for i in range(2):
            conn.send(request_bytes("POST", f"http://{host}/{i}", host, list(TEXT.items()), b"x"))
            resp = await conn.response()
            assert resp.status == 200
            assert resp.body == b'{"ok":true}'
        assert not conn.closed.is_set()
    finally:
        conn.close()
    assert [r.target for r in mock_http.requests] == ["/0", "/1"]


async def test_example_expect_100_continue(proxies: ProxyHarness, mock_http: MockUpstream) -> None:
    # Given Expect: 100-continue and a 50-byte body
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    body = b"y" * 50
    conn = await RawConn.connect(server.port)
    try:
        head = request_bytes(
            "POST", f"http://{host}/", host, [*TEXT.items(), ("Expect", "100-continue")], body
        )
        # When the client sends only the head
        conn.send(head[: -len(body)])
        # Then the proxy answers 100 Continue before the body, and the request completes
        interim = await conn.response(timeout=2)
        assert interim.head.startswith(b"HTTP/1.1 100 Continue\r\n")
        conn.send(body)
        final = await conn.response()
        assert final.status == 200
    finally:
        conn.close()
    [req] = mock_http.requests
    assert req.body == body
    assert not req.has_header("Expect")


async def test_example_mixed_actions_redact_ssn_keep_email(
    proxies: ProxyHarness, mock_http: MockUpstream, caplog: pytest.LogCaptureFixture
) -> None:
    # Given email on log and ssn on redact
    caplog.set_level(logging.INFO, logger="dlp_proxy")
    server = await proxies.start(policy={"email": "log", "ssn": "redact"})
    # When a text body with both is proxied
    async with proxied_client(server) as client:
        await client.post(
            f"http://127.0.0.1:{mock_http.port}/", content=b"a@b.io 123-45-6789", headers=TEXT
        )
    # Then only the SSN is redacted and the log line says redact
    assert mock_http.requests[0].body == b"a@b.io [REDACTED_SSN]"
    await eventually(lambda: any(e.get("event") == "request" for e in log_events(caplog)))
    assert request_event(caplog)["action"] == "redact"


def limit_request(host: str, size: int, chunked: bool) -> bytes:
    """A body of `size` bytes; for chunked over the limit, stop after the offending chunk header."""
    target = f"http://{host}/"
    if not chunked:
        data = request_bytes("POST", target, host, list(TEXT.items()), b"z" * size)
        return data if size <= 1024 else data[:-size]  # over the limit: head only
    head = request_bytes("POST", target, host, [*TEXT.items(), ("Transfer-Encoding", "chunked")])
    first = b"400\r\n" + b"z" * 1024 + b"\r\n"
    if size <= 1024:
        return head + first + b"0\r\n\r\n"
    return head + first + b"%x\r\n" % (size - 1024)


@pytest.mark.parametrize("chunked", [False, True], ids=["content-length", "chunked"])
async def test_edge_body_exactly_at_limit_is_forwarded(
    proxies: ProxyHarness, mock_http: MockUpstream, chunked: bool
) -> None:
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    conn = await RawConn.connect(server.port)
    try:
        conn.send(limit_request(host, 1024, chunked))
        assert (await conn.response()).status == 200
    finally:
        conn.close()
    assert mock_http.requests[0].body == b"z" * 1024


@pytest.mark.parametrize("chunked", [False, True], ids=["content-length", "chunked"])
async def test_edge_body_one_over_limit_gets_413(
    proxies: ProxyHarness, mock_http: MockUpstream, chunked: bool
) -> None:
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    conn = await RawConn.connect(server.port)
    try:
        conn.send(limit_request(host, 1025, chunked))
        resp = await conn.response()
        assert_proxy_error(resp.status, resp.headers, resp.body, 413)
        await conn.wait_closed()
    finally:
        conn.close()
    assert mock_http.requests == []


async def test_edge_empty_bodies_forwarded(proxies: ProxyHarness, mock_http: MockUpstream) -> None:
    server = await proxies.start()
    url = f"http://127.0.0.1:{mock_http.port}/e"
    async with proxied_client(server) as client:
        post = await client.post(url, content=b"", headers=TEXT)
        get = await client.get(url)
    assert (post.status_code, get.status_code) == (200, 200)
    first, second = mock_http.requests
    assert (first.method, first.body, first.header_values("Content-Length")) == ("POST", b"", ["0"])
    assert (second.method, second.body) == ("GET", b"")
    assert not second.has_header("Content-Length")
    assert not second.has_header("Transfer-Encoding")


async def test_edge_8kb_of_headers_is_forwarded(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    server = await proxies.start()
    pad = {f"X-Pad-{i}": "p" * 1000 for i in range(8)}
    async with proxied_client(server) as client:
        resp = await client.get(f"http://127.0.0.1:{mock_http.port}/", headers=pad)
    assert resp.status_code == 200
    assert mock_http.requests[0].header_values("X-Pad-7") == ["p" * 1000]


async def test_edge_hop_by_hop_headers_removed(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    hop = [
        ("Proxy-Connection", "keep-alive"),
        ("Proxy-Authorization", "x"),
        ("Connection", "X-Foo"),
        ("X-Foo", "1"),
        ("X-Keep", "2"),
    ]
    conn = await RawConn.connect(server.port)
    try:
        conn.send(request_bytes("POST", f"http://{host}/", host, [*TEXT.items(), *hop], b"hi"))
        assert (await conn.response()).status == 200
    finally:
        conn.close()
    [req] = mock_http.requests
    assert not req.has_header("Proxy-Connection")
    assert not req.has_header("Proxy-Authorization")
    assert not req.has_header("X-Foo")
    assert all("x-foo" not in v.lower() for v in req.header_values("Connection"))
    assert req.header_values("X-Keep") == ["2"]


async def test_edge_upgrade_websocket_gets_501(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    conn = await RawConn.connect(server.port)
    try:
        conn.send(
            request_bytes(
                "GET",
                f"http://{host}/ws",
                host,
                [("Connection", "Upgrade"), ("Upgrade", "websocket")],
            )
        )
        resp = await conn.response()
        assert_proxy_error(resp.status, resp.headers, resp.body, 501)
        await conn.wait_closed()
    finally:
        conn.close()
    assert mock_http.requests == []


async def test_edge_origin_form_to_the_proxy_gets_400(proxies: ProxyHarness) -> None:
    server = await proxies.start()
    conn = await RawConn.connect(server.port)
    try:
        conn.send(request_bytes("GET", "/", f"127.0.0.1:{server.port}"))
        resp = await conn.response()
        assert_proxy_error(resp.status, resp.headers, resp.body, 400)
        await conn.wait_closed()
    finally:
        conn.close()


async def test_api_transfer_encoding_other_than_chunked_gets_400(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    server = await proxies.start()
    host = f"127.0.0.1:{mock_http.port}"
    conn = await RawConn.connect(server.port)
    try:
        conn.send(
            request_bytes("POST", f"http://{host}/", host, [("Transfer-Encoding", "gzip, chunked")])
        )
        resp = await conn.response()
        assert_proxy_error(resp.status, resp.headers, resp.body, 400)
    finally:
        conn.close()
    assert mock_http.requests == []


# --------------------------------------------------------------------------- version 5

ANSWER_SECONDS = 2.0  # design.md Performance SLA: each request answers within 2 s
EN, EM, MINUS, ZWSP = "\u2013", "\u2014", "\u2212", "\u200b"
ESCAPED_EMAIL = b"jane\\u0040x.io"  # the escape is six characters, so a text scan never sees "@"


async def post_raw(
    server: ProxyServer, mock: MockUpstream, body: bytes, content_type: str
) -> RawResponse:
    """POST through the proxy on a new raw connection; the answer must come within 2 s."""
    host = f"127.0.0.1:{mock.port}"
    data = request_bytes("POST", f"http://{host}/", host, [("Content-Type", content_type)], body)
    return await raw_exchange(server.port, data, timeout=ANSWER_SECONDS)


def assert_blocked_ssn(resp: RawResponse) -> None:
    assert resp.status == 403, (resp.status, resp.body)
    error = resp.json()["error"]
    assert error["type"] == "blocked_by_dlp"
    assert error["data_types"] == ["ssn"]


async def test_edge_json_trailing_whitespace_and_brace_text(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given both types on redact
    server = await proxies.start()
    # When JSON followed by whitespace only, and text that only starts like JSON, are proxied
    found = await post_raw(server, mock_http, b'{"m":"a@b.io"}  \r\n\t', "text/plain")
    clean = await post_raw(server, mock_http, b'{"a":1}   ', "text/plain")
    brace = await post_raw(server, mock_http, b"{not json, a@b.com", "text/plain")
    # Then all get 200: the JSON is JSON-scanned (scenario 91) or forwarded byte for byte, and
    # the brace text is text-scanned (scenario 94)
    assert [r.status for r in (found, clean, brace)] == [200, 200, 200]
    bodies = [r.body for r in mock_http.requests]
    assert bodies == [b'{"m":"[REDACTED_EMAIL]"}', b'{"a":1}   ', b"{not json, [REDACTED_EMAIL]"]
    for req in mock_http.requests:
        assert_single_content_length(req.headers, req.body)


async def test_risk_fm34_unicode_dash_ssn_detected_and_redacted(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-34: an SSN written with Unicode dashes is not detected, or its redaction cuts the wrong
    span."""
    # Given the default config (both types on redact)
    server = await proxies.start()
    # When (a) an SSN with en dashes and (b) one with an en dash next to a ZWSP are proxied
    a = await post_raw(server, mock_http, f"ssn 123{EN}45{EN}6789 ok".encode(), "text/plain")
    b = await post_raw(server, mock_http, f"id 123{EN}45{ZWSP}{EN}6789 end".encode(), "text/plain")
    # Then both get 200 and exactly the original span is replaced
    assert (a.status, b.status) == (200, 200)
    first, second = mock_http.requests
    assert first.body == b"ssn [REDACTED_SSN] ok"
    assert first.header_values("Content-Length") == ["21"]
    assert second.body == b"id [REDACTED_SSN] end"
    assert_single_content_length(second.headers, second.body)

    # Given (c) a proxy with ssn on block
    blocking = await proxies.start(policy={"email": "redact", "ssn": "block"})
    # When an SSN with em dashes in JSON and one with minus signs in text are sent
    json_body = ('{"m":"ssn 123' + EM + "45" + EM + '6789"}').encode()
    in_json = await post_raw(blocking, mock_http, json_body, "application/json")
    in_text = await post_raw(
        blocking, mock_http, f"ssn 123{MINUS}45{MINUS}6789".encode(), "text/plain"
    )
    # Then both are blocked with data_types ["ssn"] and the mock receives nothing more
    assert_blocked_ssn(in_json)
    assert_blocked_ssn(in_text)
    assert len(mock_http.requests) == 2


async def test_risk_fm35_json_with_trailing_text_gets_400(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-35: JSON followed by trailing text falls back to the text scan, so an escaped value
    passes."""
    # Given a proxy with email on block
    blocking = await proxies.start(policy={"email": "block", "ssn": "redact"})
    # When complete JSON values followed by more text are sent, declared and sniffed
    sends = [
        (b'{"a":1} ' + ESCAPED_EMAIL, "text/plain"),
        (b'{"a":1} ' + ESCAPED_EMAIL, "application/json"),
        (b'{"a":1} x@example.com', "text/plain"),
        (b'{"a":1}{"b":2}', "application/json"),
        (b'{"a":1}\n{"b":2}', "application/json"),
    ]
    # Then each gets the 400 envelope with Connection: close and nothing reaches the mock
    for body, content_type in sends:
        resp = await post_raw(blocking, mock_http, body, content_type)
        assert_proxy_error(resp.status, resp.headers, resp.body, 400)
    # And under redact (scenario 88) the same holds for text and declared JSON
    redacting = await proxies.start()
    for content_type in ("text/plain", "application/json"):
        resp = await post_raw(redacting, mock_http, b'{"a":1} x@example.com', content_type)
        assert_proxy_error(resp.status, resp.headers, resp.body, 400)
    assert mock_http.requests == []


async def test_risk_fm36_duplicate_json_keys_kept_after_redaction(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-36: redaction collapses repeated JSON keys, so a pair is lost."""
    # Given the default config (email on redact)
    server = await proxies.start()
    cases = [
        (b'{"a":1,"a":"jane@x.com"}', b'{"a":1,"a":"[REDACTED_EMAIL]"}'),
        (b'{"a@x.io":1,"b@y.io":2}', b'{"[REDACTED_EMAIL]":1,"[REDACTED_EMAIL]":2}'),
        (b'{"o":{"k":"a@b.io","k":2}}', b'{"o":{"k":"[REDACTED_EMAIL]","k":2}}'),
        (b'{"a":1,"a":2}', b'{"a":1,"a":2}'),
    ]
    # When each JSON body with repeated keys is proxied
    for body, _ in cases:
        resp = await post_raw(server, mock_http, body, "application/json")
        assert resp.status == 200, (body, resp.body)
    # Then the mock receives every pair, in order, with one matching Content-Length
    assert [r.body for r in mock_http.requests] == [expected for _, expected in cases]
    for req in mock_http.requests:
        assert_single_content_length(req.headers, req.body)


async def test_risk_fm37_scan_helper_keeps_offload_and_original_bytes(
    proxies: ProxyHarness, mock_http: MockUpstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FM-37: the _scan refactor drops the worker-thread offload or the original-bytes rule."""
    real_inspect = scan_module.inspect_body
    on_main_thread: list[bool] = []

    def recording(
        body: bytes, content_type: str | None, redact_types: frozenset[str]
    ) -> ScanOutcome:
        on_main_thread.append(threading.current_thread() is threading.main_thread())
        return real_inspect(body, content_type, redact_types)

    # Given a 200 000-byte limit, both types on redact, and a recording inspect_body
    monkeypatch.setattr(scan_module, "inspect_body", recording)
    server = await proxies.start(max_body_bytes=200_000)
    large = b"x" * 69_993 + b" a@b.io"
    compressed = gzip.compress(b'{"m":"hello"}', mtime=0)
    assert len(large) == 70_000
    host = f"127.0.0.1:{mock_http.port}"
    gzip_request = request_bytes(
        "POST",
        f"http://{host}/",
        host,
        [("Content-Type", "application/json"), ("Content-Encoding", "gzip")],
        compressed,
    )
    # When (a) a 70 000-byte body, (b) a small body and (c) a clean gzip JSON body are proxied
    a = await post_raw(server, mock_http, large, "text/plain")
    after_a = list(on_main_thread)
    b = await post_raw(server, mock_http, b"mail a@b.io", "text/plain")
    after_b = list(on_main_thread)
    c = await raw_exchange(server.port, gzip_request, timeout=ANSWER_SECONDS)
    # Then (a) was scanned off the event loop thread and redacted
    assert (a.status, b.status, c.status) == (200, 200, 200)
    assert after_a == [False]
    big, small, clean = mock_http.requests
    assert len(big.body) == 69_993 + len(b" [REDACTED_EMAIL]")
    assert big.body.endswith(b" [REDACTED_EMAIL]")
    # And (b) was scanned on the event loop thread
    assert after_b == [False, True]
    assert small.body == b"mail [REDACTED_EMAIL]"
    # And (c) went upstream as the identical compressed bytes
    assert len(on_main_thread) == 3
    assert clean.body == compressed
    assert clean.header_values("Content-Encoding") == ["gzip"]
    assert clean.header_values("Content-Length") == [str(len(compressed))]
