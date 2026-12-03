# AI DLP Proxy

A local HTTP/HTTPS proxy that sits between a client (for example Claude Code) and AI services. It looks inside request bodies for email addresses and US Social Security Numbers and, per a YAML policy, redacts them, blocks the request or only logs them, before anything leaves the machine. It is a small version of an endpoint DLP agent.

## Job: ai-dlp-proxy

### What it does

- Listens on `127.0.0.1:3636`. Plain HTTP requests are inspected and forwarded.
- For `CONNECT` to a host in `ai_hosts` (default `api.anthropic.com`, `api.openai.com`) it does a TLS man-in-the-middle with its own local CA and inspects each request. Other hosts are tunneled untouched.
- Each type (`email`, `ssn`) has an action in `config.yaml`: `redact` (replace with `[REDACTED_EMAIL]` or `[REDACTED_SSN]` and forward), `block` (403 with the data types found, never the values) or `log`. Block beats redact, and redact beats log.
- JSON bodies are scanned on keys and string values and stay valid JSON. A body is treated as JSON when it is declared `application/json` (or `+json`) or when it starts with `{` or `[` and parses, whatever the `Content-Type` says. Other bodies are scanned as UTF-8 text. JSON that cannot be fully inspected (too deep, not re-encodable, declared in a non-UTF-8 charset) gets 400. A request with a repeated or comma-joined `Content-Type` also gets 400. Content-Length is fixed after a change, and chunked and gzip/deflate bodies are decoded first.
- A body over `max_body_bytes` (default 10 MiB) gets 413 and is never forwarded. Unknown `Content-Encoding` gets 415.
- A non-AI `CONNECT` tunnel stays open while bytes move in either direction and closes only after `idle_timeout_seconds` (default 60) with no traffic at all. A `Connection` header from the client cannot remove `Host` or `Content-Type` from the upstream request.
- The wait for the upstream response head (including `1xx` heads) uses `upstream_response_timeout_seconds` (default 600, must be above 0), because a model call can think for minutes. Connect, client reads and upstream body reads still use `idle_timeout_seconds`; an upstream that never answers gets 502.
- Logs hold only type, count, host and a masked hint such as `j***@example.com`. If the scan code crashes, the original request is forwarded and the error class is logged (fail open).

### Run

```
uv sync
uv run dlp-proxy --config config.yaml              # Ctrl+C stops cleanly
uv run dlp-proxy --config config.yaml --print-ca-path
```

No Docker and no Kubernetes: the proxy has to run on the same machine as the client.

### Use

Claude Code through the proxy, with TLS verification left on:

```
# PowerShell
scripts/claude-via-proxy.ps1
# bash
scripts/claude-via-proxy.sh
```

They set `HTTPS_PROXY=http://127.0.0.1:3636` and `NODE_EXTRA_CA_CERTS=<path to ca.pem>`, then run `claude`. Try the prompt `My email is jane.doe@example.com and my SSN is 123-45-6789`. With the sample config (`email: redact`, `ssn: block`) Claude Code shows a 403 `blocked_by_dlp`. With both on `redact`, the model sees `[REDACTED_EMAIL]` and `[REDACTED_SSN]`.

Plain HTTP example:

```
curl -x http://127.0.0.1:3636 -H "Content-Type: application/json" \
  -d '{"m":"mail jane@example.com"}' http://example.com/
```

### Tests

```
uv run pytest -q                 # 206 tests, about 37 s
uv run ruff check .
uv run mypy --strict app tests
```

### Architecture

Nine flat modules in `app/`: `config.py` (YAML plus pydantic), `detectors.py` (email and SSN regexes), `scan.py` (JSON, declared or sniffed, or text; redact; masked hints), `policy.py` (`decide`), `http1.py` (parsing, bounded body reading, response relay), `mitm.py` (CA and per-host leaf certs), `server.py` (listener, CONNECT, pipeline, shutdown), `logs.py`, `main.py` (CLI and a small ASGI shim used by the quality gate). Storage is none: only `data/ca/ca.pem` and `ca-key.pem` are written. Bodies of 64 KiB or more are scanned in a worker thread so the event loop stays free.

Email trade-offs: the pattern catches normal addresses, including plus-addressing and subdomains. It misses quoted local parts, IP-literal domains and non-ASCII addresses, and accepts some RFC-invalid forms such as `a..b@x.io`. Over-matching costs a redaction, under-matching costs a leak. SSN rules are in `docs/ssn.md`.

Not built (and how it would be): HTTP/2 and WebSocket, response and URL scanning, more PII types, metrics, other encodings, streaming scan of huge bodies. See `docs/ai-dlp-proxy/walkthrough.md`.

Details: `docs/ai-dlp-proxy/` (`design.md`, `walkthrough.md`, `progress.md`).

## Requirements

- Python 3.12 or newer
- uv
- Claude Code (Node) for the demo
- Docker and Node are not needed to run or test the proxy
