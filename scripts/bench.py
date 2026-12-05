"""Latency benchmark: small JSON requests direct and through the proxy, plus one 5 MiB body.

Run from the repo root: `uv run python -m scripts.bench`. It uses the tests' mock upstream and
plain HTTP to a host in `ai_hosts`, so the body is scanned. No network access is needed.
"""

from __future__ import annotations

import asyncio
import json
import platform
import statistics
import tempfile
import time
from pathlib import Path

import httpx

from app.config import Config
from app.server import ProxyServer
from tests.helpers import MockUpstream

REQUESTS = 200
BIG_BYTES = 5 * 1024 * 1024
SMALL = json.dumps({"model": "m", "messages": [{"role": "user", "content": "hello " * 40}]})
BIG = json.dumps({"m": "x" * (BIG_BYTES - 10)})


async def timed(client: httpx.AsyncClient, url: str, body: str) -> float:
    start = time.perf_counter()
    resp = await client.post(url, content=body, headers={"Content-Type": "application/json"})
    resp.raise_for_status()
    return (time.perf_counter() - start) * 1000


def percentile(values: list[float], pct: int) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1)))]


async def series(client: httpx.AsyncClient, url: str) -> list[float]:
    for _ in range(10):  # warm-up
        await timed(client, url, SMALL)
    return [await timed(client, url, SMALL) for _ in range(REQUESTS)]


async def main() -> None:
    mock = await MockUpstream().start()
    url = f"http://127.0.0.1:{mock.port}/v1/messages"
    with tempfile.TemporaryDirectory() as tmp:
        config = Config.model_validate(
            {
                "listen_port": 0,
                "ai_hosts": ["127.0.0.1"],
                "policy": {"email": "redact", "ssn": "block"},
                "max_body_bytes": 10 * 1024 * 1024,
                "ca_dir": str(Path(tmp) / "ca"),
            }
        )
        server = ProxyServer(config)
        await server.start()
        try:
            async with (
                httpx.AsyncClient(trust_env=False, timeout=60) as direct,
                httpx.AsyncClient(
                    proxy=f"http://127.0.0.1:{server.port}", trust_env=False, timeout=60
                ) as proxied,
            ):
                d, p = await series(direct, url), await series(proxied, url)
                big_d, big_p = await timed(direct, url, BIG), await timed(proxied, url, BIG)
        finally:
            await server.stop()
            await mock.close()
    print(f"{platform.platform()}, {platform.processor()}, Python {platform.python_version()}")
    print(f"{REQUESTS} small JSON requests ({len(SMALL)} bytes), plain HTTP, ms:")
    for name, vals in (("direct", d), ("proxy", p)):
        print(
            f"  {name:7} p50 {percentile(vals, 50):6.2f}  p99 {percentile(vals, 99):6.2f}"
            f"  mean {statistics.fmean(vals):6.2f}"
        )
    print(f"  overhead p50 {percentile(p, 50) - percentile(d, 50):.2f} ms")
    print(f"one 5 MiB body, ms: direct {big_d:.1f}, proxy {big_p:.1f}")


if __name__ == "__main__":
    asyncio.run(main())
