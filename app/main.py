"""CLI (`dlp-proxy`) and the ASGI gate shim `app` (A2)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path

from app import logs
from app.config import Config, ConfigError, load_config
from app.mitm import CertAuthority
from app.server import ProxyServer


async def _run(config: Config) -> None:
    server = ProxyServer(config)
    await server.start()
    logs.listening(config.listen_host, server.port, str(server.ca.cert_path))
    try:
        await server.serve_forever()
    finally:
        await server.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dlp-proxy", description="AI-traffic DLP proxy")
    parser.add_argument("--config", default="config.yaml", help="YAML config file")
    parser.add_argument("--print-ca-path", action="store_true", help="print the CA PEM path")
    args = parser.parse_args(argv)
    try:
        # The config is complete before anything listens (FR-10).
        config = load_config(Path(args.config))
        if args.print_ca_path:
            print(CertAuthority.load_or_create(config.ca_dir).cert_path)
            return 0
        logging.basicConfig(level=logging.INFO, format="%(message)s")
        asyncio.run(_run(config))
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 0  # Ctrl+C: clean stop
    return 0


# ---------------------------------------------------------------------- gate shim

Scope = Mapping[str, object]
Receive = Callable[[], Awaitable[Mapping[str, object]]]
Send = Callable[[dict[str, object]], Awaitable[None]]

_OPENAPI = {
    "openapi": "3.0.3",
    "info": {"title": "dlp-proxy gate shim", "version": "1.0.0"},
    "paths": {
        "/healthz": {
            "get": {
                "responses": {
                    "200": {
                        "description": "OK",
                        "content": {"application/json": {"schema": {"type": "object"}}},
                    }
                }
            }
        }
    },
}


async def _json(send: Send, status: int, payload: object) -> None:
    body = json.dumps(payload).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


async def app(scope: Scope, receive: Receive, send: Send) -> None:
    """Answers only GET /healthz and GET /openapi.json; it does not start the proxy."""
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    if scope["type"] != "http":
        return
    if scope.get("method") == "GET" and scope.get("path") == "/healthz":
        await _json(send, 200, {"status": "ok"})
    elif scope.get("method") == "GET" and scope.get("path") == "/openapi.json":
        await _json(send, 200, _OPENAPI)
    else:
        error = {"type": "not_found", "message": "Not found"}
        await _json(send, 404, {"type": "error", "error": error})
