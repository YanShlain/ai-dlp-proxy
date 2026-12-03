# AGENTS.md

## ai-dlp-proxy: Mini AI-Traffic DLP Proxy

Purpose: a local HTTP/HTTPS proxy that intercepts traffic to AI services and redacts, blocks or
logs email addresses and US SSNs in request bodies before they leave the machine.
Design: `docs/ai-dlp-proxy/design.md`. Work plan: `docs/ai-dlp-proxy/workplan.md`.
Walkthrough (decisions, scale limits, follow-up answers): `docs/ai-dlp-proxy/walkthrough.md`.
Status: version 2 (change request `docs/ai-dlp-proxy/feedback-2.md`) round 1: gate PASS, review
PASS, 183 tests (169 from version 1 plus 14 in `tests/test_content_type.py`). It closed the gap
where JSON labelled `text/plain` was text-scanned: a body that starts with `{`/`[` and parses is
JSON-scanned (FR-20, `app/scan.py`), and a repeated or comma-joined Content-Type gets 400
(FR-21, `app/http1.py`). Known residual: JSON with trailing garbage, a top-level JSON string, or
UTF-16 JSON labelled as text is text-scanned, so an escaped `@` passes (see walkthrough).
Version 1 documents are in `docs/ai-dlp-proxy/history/v1/`.

### Stack

Python 3.12+, asyncio streams (no web framework), cryptography (CA and leaf certs), pydantic
(config), PyYAML (`safe_load` only), pytest + pytest-asyncio + httpx, uv. Storage: none (only the
CA files under `data/ca`). Runs locally; no Docker.

### Layout

```
pyproject.toml  uv.lock  config.yaml
app/        main.py (CLI + gate shim), config.py, detectors.py, scan.py, policy.py,
            http1.py, mitm.py, server.py, logs.py
tests/      locked acceptance and risk tests; tests/builder/ for builder-owned extras
scripts/    claude-via-proxy.ps1, claude-via-proxy.sh (Claude Code demo)
docs/       ssn.md, ai-dlp-proxy/ (factory documents)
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

- Typed code throughout. `mypy --strict` passes, and there is no `# type: ignore` and no `# noqa`.
- Invariants are enforced in one place, as design.md "Invariants" lists: header building sets
  Content-Length from the final body, the cert cache does check-and-insert with no await, and
  upstream TLS is always verified.
- Validate everything on the server: head size, body framing, one Content-Type, decoded size
  limit, encodings, and config via pydantic.
- Never fall back to a text scan for JSON that could not be inspected (too deep, not
  re-encodable, non-UTF-8 declared charset): it gets 400 (design.md A7, A12).
- Never log or return a sensitive value. Log only type, count, host, masked hint and exception
  class name.
- The tests in `tests/` (outside `tests/builder/`) are the acceptance criteria. Do not weaken,
  skip or edit them.
- Follow the karpathy-guidelines skill: state assumptions, keep it simple, change only what the
  task needs, verify with tests.
