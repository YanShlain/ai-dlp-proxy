"""Gate shim (A2): the ASGI `app` answers /healthz and /openapi.json only."""

from __future__ import annotations

from typing import Any, cast

import httpx

from app.main import app as shim_app


def shim_client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=cast(Any, shim_app))
    return httpx.AsyncClient(transport=transport, base_url="http://shim")


async def test_api_shim_healthz() -> None:
    async with shim_client() as client:
        resp = await client.get("/healthz")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"status": "ok"}


async def test_api_shim_openapi_lists_only_healthz() -> None:
    async with shim_client() as client:
        resp = await client.get("/openapi.json")
    assert resp.status_code == 200
    doc = resp.json()
    assert str(doc["openapi"]).startswith("3.0")
    assert list(doc["paths"]) == ["/healthz"]


async def test_api_shim_unknown_path_is_404_envelope() -> None:
    async with shim_client() as client:
        resp = await client.get("/nope")
    assert resp.status_code == 404
    body = resp.json()
    assert body["type"] == "error"
    assert body["error"]["type"] == "not_found"
