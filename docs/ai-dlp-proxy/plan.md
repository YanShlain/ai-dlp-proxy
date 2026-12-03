# Plan: Mini AI-Traffic DLP Proxy

## Deliverable and layout

One Python service, a CLI proxy, in the workspace root:

- `app/` (existing): `server.py` (listener, CONNECT, tunnel), `http1.py` (parse, forward, chunked), `mitm.py` (CA and leaf certs), `detectors.py`, `scan.py` (JSON and text bodies), `policy.py`, `config.py` (YAML plus pydantic), `logs.py`, `main.py`
- `tests/` (existing, locked) and `tests/builder/` for new tests
- `config.yaml` sample (ai_hosts, policy per type, max body size, port, CA folder)
- `README.md` (email trade-offs, Claude Code demo, what we would build next) and `docs/ssn.md` (what an SSN is, valid numbers, SSA link)

## Architecture

- asyncio server; each client connection is a task.
- Startup: load YAML, validate with pydantic (every type listed, no unknown keys). Any problem exits non-zero before listening.
- Plain HTTP: parse the request, scan the body, forward, relay the response.
- CONNECT: AI host gets 200, TLS with a leaf cert signed by our CA, then the same request pipeline, with a verified TLS connection upstream. Other hosts get a raw byte tunnel.
- Pipeline: read body (decode chunked and gzip, counting decoded bytes against the limit, 413 if over) then scan then apply policy (block, redact or log) then forward with a fixed Content-Length.
- Large bodies are scanned in an executor so the loop stays free. Detectors use precompiled regexes. SSN detector filters impossible numbers.
- Any exception in scan or policy: log the error without values and forward the original.
- Storage: none; only the CA files persist.

## Change request v2 (feedback-2.md)

- Part A, Content-Type bypass: user chose both. In `app/scan.py`, a body that starts with `{` or `[` is tried with `json.loads` whatever the header says, and on success gets the JSON scan; if parsing fails it stays text-scanned. In `app/http1.py`, a repeated Content-Type header gets 400 in the existing envelope. Tests added under `tests/builder/`; the 169 existing tests must still pass.
- Part B, missing decisions: documents only. Record the three user decisions (400 on JSON re-encode or deep-nesting failure; parse and scan NaN/Infinity; `utf-8-sig` with 400 for other JSON charsets) in `design.md` (A7, Body handling) and in requirements.md Change log. No code change.

## Build order and tests (original build, done)

1. Config loading and validation (startup errors) with tests.
2. Detectors with unit tests (plus-addressing, unicode, SSN neighbors such as a longer digit run, impossible SSNs).
3. Body scanning (JSON values and keys stay valid JSON, offsets right after multiple replacements) and policy precedence.
4. HTTP/1.1 parsing, chunked, Content-Length fix, 413 limit.
5. Proxy for plain HTTP, then CONNECT tunnel, then MITM.
6. Integration test through the proxy to the mock server: redact, block, tunnel-untouched.
7. Risk tests: inspection crash (fails open), upstream handshake failure (502 and clean close), oversize body (413, nothing upstream), event loop stays responsive with a 5 MB body, graceful shutdown, no values in logs (caplog).

## How it will be run

- `uv sync`, `uv run dlp-proxy --config config.yaml`
- `uv run pytest`
- Claude Code demo: `HTTPS_PROXY=http://127.0.0.1:3636 NODE_EXTRA_CA_CERTS=<ca.pem> claude`, then a prompt with a fake email and a valid-looking fake SSN (not 000, 666, 9xx).

## Out of scope

HTTP/2, WebSocket, response inspection, URL and header scanning, other PII types, UI, metrics endpoint, authentication to the proxy, persistence, performance benchmarks.

## Skipped

- Docker and compose: the demo needs the proxy on the same host as Claude Code. proposed: ask the interviewer.
- Latency and large-body performance tests: user said not at this stage. approved by the interviewer.
- Response-direction, URL and header scanning: request bodies only, per the user's answer. approved by the interviewer.
- Metrics and health endpoint: the proxy has no HTTP API. proposed: ask the interviewer.
- Streaming (non-buffered) scan of huge bodies: bodies over the limit get 413 instead. approved by the interviewer (413 decision).
- Production DLP features (more types, Luhn-style validation, keyword dictionaries, admin API): described in README only. proposed: ask the interviewer.
- Content encodings other than gzip/deflate: rejected with 415 rather than decoded. proposed: ask the interviewer.
