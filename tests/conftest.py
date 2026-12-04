"""Shared fixtures: test PKI, mock upstreams (HTTP and HTTPS) and a proxy factory."""

from __future__ import annotations

import ssl
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
import yaml

from app.config import load_config
from app.server import ProxyServer
from tests.helpers import MockUpstream, Pki, client_context, make_test_pki, server_context


@pytest.fixture(scope="session")
def pki(tmp_path_factory: pytest.TempPathFactory) -> Pki:
    return make_test_pki(tmp_path_factory.mktemp("pki"))


@pytest.fixture
def upstream_ssl(pki: Pki) -> ssl.SSLContext:
    """The proxy's upstream context: verifying, trusts the test CA."""
    return client_context(pki.ca_cert)


@pytest_asyncio.fixture
async def mock_http() -> AsyncIterator[MockUpstream]:
    mock = await MockUpstream().start()
    yield mock
    await mock.close()


@pytest_asyncio.fixture
async def mock_https(pki: Pki) -> AsyncIterator[MockUpstream]:
    mock = await MockUpstream().start(tls=server_context(pki))
    yield mock
    await mock.close()


class ProxyHarness:
    """Starts `ProxyServer`s from a YAML config (Acceptance Scenarios defaults) and stops them."""

    def __init__(self, tmp: Path, upstream_ssl: ssl.SSLContext) -> None:
        self.tmp = tmp
        self.ca_dir = tmp / "ca"
        self.upstream_ssl = upstream_ssl
        self._running: list[ProxyServer] = []
        self._count = 0

    def config_dict(
        self,
        policy: dict[str, str] | None = None,
        max_body_bytes: int = 1024,
        ai_hosts: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "listen_host": "127.0.0.1",
            "listen_port": 0,
            "ai_hosts": ["localhost", "127.0.0.1"] if ai_hosts is None else ai_hosts,
            "policy": policy or {"email": "redact", "ssn": "redact"},
            "max_body_bytes": max_body_bytes,
            "on_oversize": "reject",  # the locked 413 tests; the default is "pass"
            "shutdown_grace_seconds": 1,
            "ca_dir": str(self.ca_dir),
        }

    async def start(
        self,
        policy: dict[str, str] | None = None,
        max_body_bytes: int = 1024,
        ai_hosts: list[str] | None = None,
        trust_test_ca: bool = True,
    ) -> ProxyServer:
        self._count += 1
        path = self.tmp / f"config-{self._count}.yaml"
        path.write_text(
            yaml.safe_dump(self.config_dict(policy, max_body_bytes, ai_hosts)), encoding="utf-8"
        )
        config = load_config(path)
        if trust_test_ca:
            server = ProxyServer(config, upstream_ssl=self.upstream_ssl)
        else:
            server = ProxyServer(config)
        await server.start()
        self._running.append(server)
        return server

    async def stop(self, server: ProxyServer) -> None:
        self._running.remove(server)
        await server.stop()

    async def close(self) -> None:
        for server in list(self._running):
            await self.stop(server)


@pytest_asyncio.fixture
async def proxies(tmp_path: Path, upstream_ssl: ssl.SSLContext) -> AsyncIterator[ProxyHarness]:
    harness = ProxyHarness(tmp_path, upstream_ssl)
    yield harness
    await harness.close()


def proxy_url(server: ProxyServer) -> str:
    return f"http://127.0.0.1:{server.port}"


def proxied_client(
    server: ProxyServer, verify: ssl.SSLContext | bool = True, timeout: float = 10.0
) -> httpx.AsyncClient:
    """An httpx client that sends everything through the proxy (no env proxies)."""
    return httpx.AsyncClient(
        proxy=proxy_url(server), verify=verify, trust_env=False, timeout=timeout
    )


# Marker per test, by file, so a group runs on its own (`pytest -m acceptance`). Kept here so the
# locked test files stay untouched.
_MARKER_BY_FILE = {
    "test_integration.py": "acceptance",
    "test_passthrough.py": "acceptance",
    "test_risks.py": "security",
    "test_timeouts_and_headers.py": "protocol",
    "test_content_type.py": "unit",
    "test_detectors.py": "unit",
    "test_scan.py": "unit",
    "test_policy.py": "unit",
    "test_config.py": "unit",
    "test_shim.py": "unit",
    "test_perf.py": "perf",
}


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        path = Path(str(item.fspath))
        marker = "builder" if path.parent.name == "builder" else _MARKER_BY_FILE.get(path.name)
        if marker:
            item.add_marker(getattr(pytest.mark, marker))
