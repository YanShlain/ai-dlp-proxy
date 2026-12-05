# AGENTS.md

## ai-dlp-proxy: Mini AI-Traffic DLP Proxy

Purpose: a local HTTP/HTTPS proxy that intercepts traffic to AI services and redacts, blocks or
logs email addresses and US SSNs in request bodies before they leave the machine.
Design: `docs/design.md`. Decisions, limitations and how to run it: `SOLUTION.md`.
Brief: `docs/ORIGINAL_REQUIREMENTS.md`, `docs/OPTIONAL_REQUIREMENTS.md`.
Job files (spec, tests, walkthrough, progress): `docs/ai-dlp-proxy/`.
Inspection scope: only hosts in `ai_hosts` are inspected, for HTTPS (MITM) and plain HTTP alike.
The decision uses the target host, never the `Host` header. Other hosts pass untouched: CONNECT
gets a raw tunnel, plain HTTP is streamed as sent (framing checks only). `tests/conftest.py` lists
`localhost` and `127.0.0.1` in `ai_hosts` so the tests reach the inspected path.
A complete JSON value followed by text gets 400. Repeated JSON keys are kept after a redaction.
Unicode dashes (U+2010 to U+2015, U+2212) count as `-` in SSNs. The scan block is
`ProxyServer._scan()` in `app/server.py`.
Known limitation: a top-level JSON string, UTF-16 JSON labelled as text, or JSON with invalid
UTF-8 is text-scanned, so an escaped `@` passes (see `SOLUTION.md`, Known limitations).

### Stack

Python 3.12+, asyncio streams (no web framework), cryptography (CA and leaf certs), pydantic
(config), PyYAML (`safe_load` only), pytest + pytest-asyncio + httpx, uv. Storage: none (only the
CA files under `data/ca`). Runs locally; no Docker.

### Layout

```
pyproject.toml  uv.lock  config.yaml
app/        main.py (CLI), config.py, detectors.py, scan.py, policy.py,
            http1.py, mitm.py, server.py, logs.py
tests/      locked acceptance, detector and risk tests (116); tests/builder/ for builder-owned extras
            (empty: v5 reduced the suite)
scripts/    claude-via-proxy.ps1, claude-via-proxy.sh (Claude Code demo)
docs/       design.md, ssn.md, ORIGINAL_REQUIREMENTS.md, OPTIONAL_REQUIREMENTS.md, demo screenshots
.claude/    code-factory skill, its role agents (cf-*.md) and the karpathy-guidelines skill
```

### Commands

| Task | Command |
|---|---|
| install | `uv sync` |
| run | `uv run dlp-proxy --config config.yaml` |
| CA path | `uv run dlp-proxy --config config.yaml --print-ca-path` |
| test | `uv run pytest -q` |
| lint | `uv run ruff check .` |
| type-check | `uv run mypy --strict app tests` |

### Rules

- Typed code throughout. `mypy --strict` passes, and there is no `# type: ignore` and no `# noqa`
  (inline). The one config-level ruff ignore (`BLE001` for `app/server.py` in `pyproject.toml`)
  covers the two deliberate blind catches; keep it, `uv run ruff check .` needs it.
- Invariants are enforced in one place, as design.md "Invariants" lists: header building sets
  Content-Length from the final body and never lets `Connection` drop Host or Content-Type, the
  cert cache does check-and-insert with no await, upstream TLS is always verified, a raw tunnel's
  idleness is decided only by its both-direction watchdog, and the long response timeout is used
  only for the response head.
- Validate everything on the server: head size, body framing, one Content-Type, decoded size
  limit, encodings, and config via pydantic. The Content-Type, size and encoding rules apply to
  AI hosts only; head size and framing apply to every request.
- Never fall back to a text scan for JSON that could not be inspected (too deep, not
  re-encodable, non-UTF-8 declared charset): it gets 400 (design.md A7, A12).
- Never log or return a sensitive value. Log only type, count, host, masked hint and exception
  class name.
- The tests in `tests/` (outside `tests/builder/`) are the acceptance criteria. Do not weaken,
  skip or edit them.
- Follow the karpathy-guidelines skill: state assumptions, keep it simple, change only what the
  task needs, verify with tests.
