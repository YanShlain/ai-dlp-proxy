# AI DLP Proxy

A local HTTP/HTTPS proxy that sits between a client (for example Claude Code) and AI services. It
finds email addresses and US Social Security Numbers in request bodies and, per a YAML policy,
redacts them, blocks the request or only logs them, before anything leaves the machine.

**Read [`SOLUTION.md`](SOLUTION.md)**: how to run it and trust the CA, design choices, detection
trade-offs, known limitations and time spent. The full specification is in
[`docs/design.md`](docs/design.md).

## Quick start

Requirements: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run dlp-proxy --config config.yaml                  # 127.0.0.1:3636, Ctrl+C stops cleanly
uv run dlp-proxy --config config.yaml --print-ca-path  # CA for NODE_EXTRA_CA_CERTS
```

Claude Code through the proxy (TLS verification stays on): `scripts/claude-via-proxy.ps1` or
`scripts/claude-via-proxy.sh`.

Plain HTTP example:

```
curl -x http://127.0.0.1:3636 -H "Content-Type: application/json" \
  -d '{"m":"mail jane@example.com"}' http://example.com/
```

## Tests

```
uv run pytest -q                 # 213 tests, about 40 s
uv run pytest -m acceptance      # the 25 end-to-end tests that prove the brief
uv run ruff check .
uv run mypy --strict app tests
```

## Layout

```
app/        config.py, detectors.py, scan.py, policy.py, http1.py, mitm.py, server.py, logs.py, main.py
tests/      unit, integration and risk tests (mock upstreams, no network needed)
scripts/    Claude Code demo helpers
docs/       design.md (full spec), ssn.md (SSN rules)
config.yaml sample policy: email redact, ssn block; oversized bodies pass unscanned (logged)
```
