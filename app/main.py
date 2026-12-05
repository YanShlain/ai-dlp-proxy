"""CLI (`dlp-proxy`)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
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

