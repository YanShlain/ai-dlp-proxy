# AI DLP Proxy

A local HTTP/HTTPS proxy that sits between a client (for example Claude Code) and AI services. It
finds email addresses and US Social Security Numbers in request bodies and, per a YAML policy,
redacts them, blocks the request or only logs them, before anything leaves the machine.

**Read [`SOLUTION.md`](SOLUTION.md)**: how to run it and trust the CA, design choices, detection
trade-offs, known limitations and time spent. The full specification is in
[`docs/design.md`](docs/design.md). The factory job files for this version (spec, tests,
walkthrough, progress) are in [`docs/ai-dlp-proxy/`](docs/ai-dlp-proxy/).

## Quick start

Requirements: Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run dlp-proxy --config config.yaml                  # 127.0.0.1:3636, Ctrl+C stops cleanly
uv run dlp-proxy --config config.yaml --print-ca-path  # CA for NODE_EXTRA_CA_CERTS
```

To test the DLP proxy on Claude Code requests (TLS verification stays on), run
`scripts/claude-via-proxy.ps1` or `scripts/claude-via-proxy.sh`.

Only hosts in `ai_hosts` are inspected, on HTTPS (CONNECT) and on plain HTTP. Every other host is
forwarded untouched (no scan, no size limit). Plain HTTP example, with `example.com` added to
`ai_hosts` in `config.yaml`:

```
curl -x http://127.0.0.1:3636 -H "Content-Type: application/json" \
  -d '{"m":"mail jane@example.com"}' http://example.com/
```

Without that entry the same request is forwarded as sent and logged with `"action":"passthrough"`.

Version 5 notes: a complete JSON value followed by text gets 400, repeated JSON keys are kept
after a redaction, and SSNs written with Unicode dashes (`123–45–6789`) are found.

## Tests

```
uv run pytest -q                 # 116 tests, about 12 s
uv run pytest -m acceptance      # the 51 end-to-end tests that prove the brief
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
