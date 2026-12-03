"""Builder checks for failure paths the locked tests cannot reach from outside."""

from __future__ import annotations

import codecs
from pathlib import Path

import pytest

from app.config import ConfigError
from app.http1 import BadRequest
from app.mitm import CertAuthority
from app.scan import inspect_body
from tests.conftest import ProxyHarness, proxied_client
from tests.helpers import MockUpstream


def test_internal_ca_key_that_does_not_match_cert_is_a_startup_error(tmp_path: Path) -> None:
    # Data Model: a key that does not match the cert is a startup error, not a silent regeneration.
    CertAuthority.load_or_create(tmp_path / "a")
    CertAuthority.load_or_create(tmp_path / "b")
    (tmp_path / "a" / "ca-key.pem").write_bytes((tmp_path / "b" / "ca-key.pem").read_bytes())
    with pytest.raises(ConfigError, match="do not match"):
        CertAuthority.load_or_create(tmp_path / "a")


# "jane" + JSON escape (backslash, "u0040") + "example.com": no literal at-sign in the bytes.
ESCAPED_EMAIL = b'"jane' + bytes([92]) + b'u0040example.com"'


@pytest.mark.parametrize(
    "body",
    [
        b'{"n":1e999,"m":' + ESCAPED_EMAIL + b',"s":"123-45-6789"}',  # overflows to infinity
        b'{"u":"\\ud800","m":' + ESCAPED_EMAIL + b',"s":"123-45-6789"}',  # lone surrogate
    ],
)
def test_internal_json_that_cannot_be_reencoded_is_rejected(body: bytes) -> None:
    # A JSON redaction that cannot be re-encoded fails closed: no raw-text fallback (A7 deviation).
    with pytest.raises(BadRequest):
        inspect_body(body, "application/json", frozenset({"email", "ssn"}))


def test_internal_deeply_nested_json_is_rejected() -> None:
    # json.loads raises RecursionError on deep nesting; \u escapes there cannot be scanned.
    body = b"[" * 100_000 + ESCAPED_EMAIL + b"]" * 100_000
    with pytest.raises(BadRequest):
        inspect_body(body, "application/json", frozenset({"email"}))


async def test_internal_unencodable_json_never_reaches_upstream(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # email: block, ssn: redact. The SSN redaction cannot be re-encoded, so the escaped
    # email must not leave the machine: the proxy answers 400 and sends nothing upstream.
    server = await proxies.start(policy={"email": "block", "ssn": "redact"})
    body = b'{"n":1e999,"m":' + ESCAPED_EMAIL + b',"s":"123-45-6789"}'
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/",
            content=body,
            headers={"Content-Type": "application/json"},
        )
    assert resp.status_code == 400
    assert resp.json()["error"]["type"] == "invalid_request"
    assert mock_http.requests == []


async def test_internal_json_with_nan_is_scanned_and_blocked(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # A bare NaN is parsed like any JSON, so the escaped email is decoded and blocked.
    server = await proxies.start(policy={"email": "block", "ssn": "redact"})
    body = b'{"m":' + ESCAPED_EMAIL + b',"x":NaN}'
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/",
            content=body,
            headers={"Content-Type": "application/json"},
        )
    assert resp.status_code == 403
    assert mock_http.requests == []


def test_internal_json_with_bom_is_decoded_and_scanned() -> None:
    # A UTF-8 BOM must not turn valid JSON into a raw-text scan that misses \u escapes.
    body = codecs.BOM_UTF8 + b'{"m":' + ESCAPED_EMAIL + b"}"
    out = inspect_body(body, "application/json", frozenset({"email"}))
    assert out.counts == {"email": 1}
    assert out.body == b'{"m":"[REDACTED_EMAIL]"}'


@pytest.mark.parametrize("charset", ["utf-16", "UTF-16LE", "latin-1"])
def test_internal_json_in_another_charset_is_rejected(charset: str) -> None:
    body = '{"m":"jane@example.com"}'.encode("utf-16")
    with pytest.raises(BadRequest):
        inspect_body(body, f"application/json; charset={charset}", frozenset({"email"}))


async def test_internal_json_with_huge_integer_is_rejected_not_text_scanned(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # json.loads refuses ints over 4300 digits with a plain ValueError; the body is still JSON,
    # so it must fail closed instead of falling back to a text scan that misses \u escapes.
    server = await proxies.start(policy={"email": "block", "ssn": "redact"}, max_body_bytes=10_000)
    body = b'{"n":' + b"1" * 5000 + b',"m":' + ESCAPED_EMAIL + b"}"
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/",
            content=body,
            headers={"Content-Type": "application/json"},
        )
    assert resp.status_code == 400
    assert mock_http.requests == []


async def test_internal_json_repeated_key_values_are_all_scanned(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    # json.loads keeps only the last value of a repeated key; the earlier one must be scanned too.
    server = await proxies.start(policy={"email": "block", "ssn": "redact"})
    body = b'{"m":' + ESCAPED_EMAIL + b',"m":"hi"}'
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/",
            content=body,
            headers={"Content-Type": "application/json"},
        )
    assert resp.status_code == 403
    assert mock_http.requests == []
