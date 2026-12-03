"""FR-7 responsiveness check (Performance SLA). Slow: about 3 s."""

from __future__ import annotations

import asyncio
import threading
import time

import httpx
import pytest

import app.scan as scan_module
from app.scan import ScanOutcome
from tests.conftest import ProxyHarness, proxy_url
from tests.helpers import MockUpstream

LARGE_SCAN_DELAY = 2.0
BUDGET_SECONDS = 1.0
MIB = 1024 * 1024


async def test_perf_event_loop_responsive_during_large_scan(
    proxies: ProxyHarness, mock_http: MockUpstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_inspect = scan_module.inspect_body
    large_scan_started = threading.Event()

    def slow_for_large_bodies(
        body: bytes, content_type: str | None, redact_types: frozenset[str]
    ) -> ScanOutcome:
        # A large body scanned on the event loop would freeze it for LARGE_SCAN_DELAY seconds.
        if len(body) >= MIB:
            large_scan_started.set()
            time.sleep(LARGE_SCAN_DELAY)
        return real_inspect(body, content_type, redact_types)

    monkeypatch.setattr(scan_module, "inspect_body", slow_for_large_bodies)
    server = await proxies.start(max_body_bytes=10_485_760)
    url = f"http://127.0.0.1:{mock_http.port}/"
    headers = {"Content-Type": "text/plain"}
    large_body = b"x" * (5 * MIB - 32) + b" jane@example.com"
    small_body = b"small a@b.io"

    # The clients run in worker threads, so a blocked proxy loop cannot pause the timer.
    large_client = httpx.Client(proxy=proxy_url(server), trust_env=False, timeout=30)
    small_client = httpx.Client(proxy=proxy_url(server), trust_env=False, timeout=30)

    def send_large() -> httpx.Response:
        return large_client.post(url, content=large_body, headers=headers)

    def send_small_during_large_scan() -> tuple[int, float]:
        assert large_scan_started.wait(10), "large scan never started"
        started = time.perf_counter()
        resp = small_client.post(url, content=small_body, headers=headers)
        return resp.status_code, time.perf_counter() - started

    try:
        warm = await asyncio.to_thread(small_client.post, url, content=small_body, headers=headers)
        assert warm.status_code == 200
        large, (small_status, small_seconds) = await asyncio.gather(
            asyncio.to_thread(send_large), asyncio.to_thread(send_small_during_large_scan)
        )
    finally:
        large_client.close()
        small_client.close()

    assert small_status == 200
    assert small_seconds < BUDGET_SECONDS, f"small request took {small_seconds:.2f} s"
    assert large.status_code == 200
    large_received = [r.body for r in mock_http.requests if len(r.body) > MIB]
    assert len(large_received) == 1
    assert b"jane@example.com" not in large_received[0]
    assert large_received[0].endswith(b" [REDACTED_EMAIL]")
