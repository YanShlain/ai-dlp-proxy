"""Builder checks: body bytes change only after a redaction (compressed bodies stay compressed)."""

from __future__ import annotations

import gzip

import pytest

import app.scan as scan_module
from app.scan import ScanOutcome
from tests.conftest import ProxyHarness, proxied_client
from tests.helpers import MockUpstream

GZIP_JSON = {"Content-Type": "application/json", "Content-Encoding": "gzip"}


def content_encoding(headers: list[tuple[str, str]]) -> list[str]:
    return [v for k, v in headers if k.lower() == "content-encoding"]


async def test_internal_clean_gzip_body_is_forwarded_as_sent(
    proxies: ProxyHarness, mock_http: MockUpstream
) -> None:
    server = await proxies.start()
    sent = gzip.compress(b'{"m":"nothing sensitive here"}')
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/", content=sent, headers=GZIP_JSON
        )
    assert resp.status_code == 200
    [req] = mock_http.requests
    assert req.body == sent
    assert content_encoding(req.headers) == ["gzip"]


async def test_internal_fail_open_forwards_the_original_compressed_bytes(
    proxies: ProxyHarness, mock_http: MockUpstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(body: bytes, content_type: str | None, redact_types: frozenset[str]) -> ScanOutcome:
        raise RuntimeError("boom")

    monkeypatch.setattr(scan_module, "inspect_body", boom)
    server = await proxies.start()
    sent = gzip.compress(b'{"m":"mail jane@example.com"}')
    async with proxied_client(server) as client:
        resp = await client.post(
            f"http://127.0.0.1:{mock_http.port}/", content=sent, headers=GZIP_JSON
        )
    assert resp.status_code == 200
    [req] = mock_http.requests
    assert req.body == sent
    assert content_encoding(req.headers) == ["gzip"]
