"""Version 2: Content-Type sniffing (FR-20) and repeated Content-Type (FR-21).

Scenarios 41-50 and FM-19..FM-21 in design.md. The escaped `@` is built from bytes so that no
literal `@` appears in the JSON bodies that must be decoded to be detected.
"""

from __future__ import annotations

import json
import time

import pytest

from app.http1 import BadRequest
from app.scan import inspect_body
from tests.conftest import ProxyHarness, proxied_client
from tests.helpers import MockUpstream, RawConn, assert_proxy_error, request_bytes

ESC = bytes([92]) + b"u0040"  # backslash u 0 0 4 0: a JSON-escaped "@"
HIDDEN = b'{"m":"jane' + ESC + b'example.com"}'
REDACTED = b'{"m":"[REDACTED_EMAIL]"}'
SHORT_HIDDEN = b'{"m":"a' + ESC + b'b.io"}'
EMAIL = frozenset({"email"})
BLOCK = {"email": "block", "ssn": "redact"}
REDACT = {"email": "redact", "ssn": "redact"}


def content_length(headers: list[tuple[str, str]]) -> list[str]:
    return [v for k, v in headers if k.lower() == "content-length"]


# --------------------------------------------------------------------------- examples


async def test_example_json_labelled_text_is_blocked(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given email on block
    server = await proxies.start(policy=BLOCK)
    # When a JSON body hiding an escaped email is POSTed as text/plain
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/v1/messages",
            content=HIDDEN,
            headers={"Content-Type": "text/plain"},
        )
    # Then it gets 403 blocked_by_dlp for email and the mock receives nothing
    assert resp.status_code == 403
    assert resp.json()["error"]["type"] == "blocked_by_dlp"
    assert resp.json()["error"]["data_types"] == ["email"]
    assert mock_http.requests == []


async def test_example_json_labelled_text_is_redacted_as_json(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given email on redact
    server = await proxies.start(policy=REDACT)
    # When the same body is POSTed as text/plain
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/v1/messages",
            content=HIDDEN,
            headers={"Content-Type": "text/plain"},
        )
    # Then the mock receives exactly the redacted JSON with a matching Content-Length
    assert resp.status_code == 200
    [req] = mock_http.requests
    assert req.body == REDACTED
    assert json.loads(req.body) == {"m": "[REDACTED_EMAIL]"}
    assert content_length(req.headers) == [str(len(req.body))]


async def test_example_json_array_without_content_type_is_redacted(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given email on redact
    server = await proxies.start(policy=REDACT)
    # When a JSON array hiding an escaped email is POSTed with no Content-Type header
    body = b'[{"k":"a' + ESC + b'b.io"}]'
    async with proxied_client(server) as client:
        resp = await client.post(f"http://127.0.0.1:{mock_http.port}/v1/messages", content=body)
    # Then the mock receives the redacted JSON array
    assert resp.status_code == 200
    [req] = mock_http.requests
    assert not req.has_header("content-type")
    assert req.body == b'[{"k":"[REDACTED_EMAIL]"}]'


# --------------------------------------------------------------------------- boundaries and traps


@pytest.mark.parametrize(
    "body",
    [b'  \r\n\t' + SHORT_HIDDEN, b"\xef\xbb\xbf" + SHORT_HIDDEN],
    ids=["whitespace", "utf8-bom"],
)
def test_edge_sniff_skips_whitespace_and_bom(body: bytes) -> None:
    # Given a text/plain body that is JSON after whitespace or a UTF-8 BOM
    # When it is inspected with email on redact
    outcome = inspect_body(body, "text/plain", EMAIL)
    # Then it is JSON-scanned: the escaped email is redacted and counted
    assert outcome.body == REDACTED
    assert outcome.counts == {"email": 1}


def test_edge_sniffed_json_without_findings_is_the_same_object() -> None:
    # Given a text/plain JSON body with no findings and unusual spacing
    body = b'{ "a" : 1.10 }'
    # When it is inspected
    outcome = inspect_body(body, "text/plain", EMAIL)
    # Then the very same bytes object comes back
    assert outcome.body is body
    assert outcome.counts == {}


def test_edge_text_that_only_looks_like_json_is_text_scanned() -> None:
    # Given text/plain bodies that start with { or [ but are not JSON
    looks = b"{not json, a@b.com"
    unfinished = b"[1, 2"
    # When they are inspected
    redacted = inspect_body(looks, "text/plain", EMAIL)
    unchanged = inspect_body(unfinished, "text/plain", EMAIL)
    # Then they are text-scanned and nothing is rejected
    assert redacted.body == b"{not json, [REDACTED_EMAIL]"
    assert redacted.counts == {"email": 1}
    assert unchanged.body is unfinished


def test_edge_sniffed_deep_json_is_rejected_not_text_scanned() -> None:
    # Given a text/plain JSON body nested 100 000 deep around an escaped email
    body = b"[" * 100_000 + b'"jane' + ESC + b'example.com"' + b"]" * 100_000
    # When it is inspected
    start = time.perf_counter()
    with pytest.raises(BadRequest):
        inspect_body(body, "text/plain", EMAIL)
    # Then it raises BadRequest (no text fallback), in under 2 s
    assert time.perf_counter() - start < 2.0


def test_edge_charset_rejection_is_for_declared_json_only() -> None:
    # Given a JSON body with an email
    body = b'{"m":"a@b.io"}'
    # When it is labelled text/plain in latin-1
    outcome = inspect_body(body, "text/plain; charset=latin-1", EMAIL)
    # Then it is scanned and redacted, not rejected
    assert outcome.body == REDACTED
    # And declared JSON in UTF-16 is still rejected
    with pytest.raises(BadRequest):
        inspect_body(body, "application/json; charset=utf-16", EMAIL)


async def test_edge_comma_inside_content_type_parameters_is_forwarded(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given one Content-Type whose only comma is inside a parameter
    server = await proxies.start(policy=REDACT)
    content_type = 'text/plain; foo="a,b"'
    # When a text body with an email is POSTed
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/",
            content=b"mail a@b.io",
            headers={"Content-Type": content_type},
        )
    # Then it is forwarded and redacted, with the Content-Type unchanged
    assert resp.status_code == 200
    [req] = mock_http.requests
    assert req.body == b"mail [REDACTED_EMAIL]"
    assert req.header_values("content-type") == [content_type]


async def test_edge_get_with_two_content_types_gets_400(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # Given a GET with no body and two Content-Type headers
    server = await proxies.start(policy=REDACT)
    host = f"127.0.0.1:{mock_http.port}"
    headers = [("Content-Type", "application/json"), ("Content-Type", "text/plain")]
    # When it is sent through the proxy
    conn = await RawConn.connect(server.port)
    try:
        conn.send(request_bytes("GET", f"http://{host}/", host, headers))
        resp = await conn.response(timeout=2.0)
    finally:
        conn.close()
    # Then it gets 400 invalid_request and the mock receives nothing
    assert_proxy_error(resp.status, resp.headers, resp.body, 400)
    assert mock_http.requests == []


# --------------------------------------------------------------------------- risks


async def test_risk_fm19_json_labelled_text_is_json_scanned(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-19: JSON mislabelled as text hides an escaped email."""
    url = f"http://127.0.0.1:{mock_http.port}/v1/messages"
    blocker = await proxies.start(policy=BLOCK)
    labels: list[dict[str, str]] = [
        {"Content-Type": "text/plain"},
        {"Content-Type": "application/octet-stream"},
        {},
    ]
    async with proxied_client(blocker) as client:
        for headers in labels:
            resp = await client.post(url, content=HIDDEN, headers=headers)
            assert resp.status_code == 403, headers
            assert resp.json()["error"]["type"] == "blocked_by_dlp"
            assert resp.json()["error"]["data_types"] == ["email"]
    assert mock_http.requests == []

    redactor = await proxies.start(policy=REDACT)
    async with proxied_client(redactor) as client:
        resp = await client.post(url, content=HIDDEN, headers={"Content-Type": "text/plain"})
    assert resp.status_code == 200
    [req] = mock_http.requests
    assert req.body == REDACTED
    assert json.loads(req.body) == {"m": "[REDACTED_EMAIL]"}
    assert content_length(req.headers) == ["24"]
    assert all(b"jane" not in r.body for r in mock_http.requests)


async def test_risk_fm20_repeated_content_type_rejected(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-20: repeated or comma-joined Content-Type."""
    server = await proxies.start(policy=REDACT)
    host = f"127.0.0.1:{mock_http.port}"
    cases: list[list[tuple[str, str]]] = [
        [("Content-Type", "application/json"), ("Content-Type", "text/plain")],
        [("Content-Type", "application/json, text/plain")],
        [("Content-Type", "application/json"), ("Content-Type", "application/json")],
    ]
    for headers in cases:
        conn = await RawConn.connect(server.port)
        try:
            conn.send(request_bytes("POST", f"http://{host}/", host, headers, HIDDEN))
            resp = await conn.response(timeout=2.0)
        finally:
            conn.close()
        assert_proxy_error(resp.status, resp.headers, resp.body, 400)
    assert mock_http.requests == []


async def test_risk_fm21_text_starting_with_brace_is_text_scanned(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    """FM-21: sniffing turns plain text that starts with { into a 400 or drops its scan."""
    server = await proxies.start(policy=REDACT)
    url = f"http://127.0.0.1:{mock_http.port}/"
    async with proxied_client(server) as client:
        for body in (b"{not json, a@b.com", b"[draft] mail a@b.com"):
            resp = await client.post(url, content=body, headers={"Content-Type": "text/plain"})
            assert resp.status_code == 200, body
    assert [r.body for r in mock_http.requests] == [
        b"{not json, [REDACTED_EMAIL]",
        b"[draft] mail [REDACTED_EMAIL]",
    ]
    for req in mock_http.requests:
        assert content_length(req.headers) == [str(len(req.body))]
