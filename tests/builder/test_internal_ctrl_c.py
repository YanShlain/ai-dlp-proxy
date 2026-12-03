"""Builder checks for the CLI Ctrl+C path (FR-15): cancel -> stop() -> exit 0."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from pathlib import Path

import pytest

import app.main as cli
from app.config import Config
from app.server import ProxyServer


async def test_internal_cancelled_run_stops_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    servers: list[ProxyServer] = []

    class Recording(ProxyServer):
        def __init__(self, config: Config) -> None:
            super().__init__(config)
            servers.append(self)

    monkeypatch.setattr(cli, "ProxyServer", Recording)
    config = Config.model_validate(
        {"listen_port": 0, "ai_hosts": ["api.example"], "policy": {"email": "log", "ssn": "log"},
         "ca_dir": tmp_path / "ca"}
    )
    task = asyncio.create_task(cli._run(config))
    while not servers or servers[0]._server is None:
        await asyncio.sleep(0.01)
    port = servers[0].port
    task.cancel()  # what asyncio.run does to the main task on Ctrl+C
    with pytest.raises(asyncio.CancelledError):
        await task
    assert servers[0].active_connections == 0
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)  # the listener is closed


def test_internal_keyboard_interrupt_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "config.yaml"
    config.write_text(f"ai_hosts: [api.example]\npolicy: {{email: log, ssn: log}}\n"
                      f"ca_dir: {(tmp_path / 'ca').as_posix()}\n")

    def interrupted(coro: Coroutine[object, object, None]) -> None:
        coro.close()
        raise KeyboardInterrupt

    monkeypatch.setattr(asyncio, "run", interrupted)  # the module app.main calls
    assert cli.main(["--config", str(config)]) == 0
