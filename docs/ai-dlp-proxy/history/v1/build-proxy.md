STATUS: READY

Round 7 fixes (from rounds/6/review.md, plus the user's decision on the BOM/charset nit):
- **Valid JSON that `json.loads` refuses no longer falls back to the text scan.** `inspect_body`
  now treats only `json.JSONDecodeError` and `UnicodeDecodeError` as "not JSON / not UTF-8"
  (`app/scan.py:120-121`, scanned as text, scenario 31 unchanged). Any other `ValueError` (for
  example an integer over CPython's 4300-digit limit) or a `RecursionError` gives
  `400 invalid_request` (`app/scan.py:122-125`). The `:113` comment is fixed.
- **BOM and charset (user decision "Yes, include it"; deviation from design.md, which is
  locked).** Declared JSON is decoded with `utf-8-sig` (`app/scan.py:94-95`), so a UTF-8 BOM is
  stripped and the body gets the full JSON scan. If it is redacted, the re-encoded body has no
  BOM. If it is not redacted, the original bytes are forwarded. Declared JSON whose `charset` parameter is
  not `utf-8`/`utf8` (for example `utf-16`) gets `400 invalid_request` before parsing
  (`app/scan.py:84-89,115-117`). A missing charset means UTF-8 (RFC 8259).
- New builder tests in `tests/builder/test_internal_failures.py`:
  `test_internal_json_with_huge_integer_is_rejected_not_text_scanned` (5000-digit int plus escaped
  email under `email: block`: 400, mock gets nothing; it gave 413 until `max_body_bytes=10_000`),
  `test_internal_json_with_bom_is_decoded_and_scanned` (BOM built with `codecs.BOM_UTF8`: count 1,
  redacted), `test_internal_json_in_another_charset_is_rejected` (utf-16, UTF-16LE, latin-1).
- Escapes checked on disk: the file is pure ASCII, and the only backslashes are the existing
  `\\ud800` literal and three `\u` mentions in comments. `ESCAPED_EMAIL` is still `bytes([92])`.
- Still not changed: the 4xx paths log `protocol_error` but no `request` line; `scan.py` still
  imports `BadRequest` from `http1`.
- Local checks: ruff (gate flags) passes, mypy --strict passes (24 files),
  `pytest -q tests/builder/test_internal_failures.py tests/test_scan.py` 29 passed.

Round 6 fixes (from rounds/5/review.md):
- **Repeated JSON keys are now all scanned.** `json.loads` uses `object_pairs_hook=_Pairs`
  (`app/scan.py:86`), so every (key, value) pair is kept. `_Scanner.walk` scans each pair and
  rebuilds the dict, and the later value wins as FR-8 says (`app/scan.py:63-76`).
  `{"m":"jane@example.com","m":"hi"}` now gives `counts={'email': 1}`: 403 under block, and
  `{"m":"hi"}` under redact.
- **`ESCAPED_EMAIL` really is escaped now.** It is built as
  `b'"jane' + bytes([92]) + b'u0040example.com"'` (`tests/builder/test_internal_failures.py:27`),
  so the source has no escape sequence that could get decoded on the way to disk. Checked:
  `b'@' in ESCAPED_EMAIL` is False, and the only `@` in the file is the `@pytest` decorator.
  Also checked that the NaN test fails without the round 5 fix: with the old `parse_constant`
  rejection, the body falls back to the text scan and the result is `counts={}`.
- New builder test `test_internal_json_repeated_key_values_are_all_scanned`: the escaped email
  sits in the first of two equal keys, under `email: block`. It expects 403 and nothing
  upstream. It fails on the round 5 code, where `json.loads` gives `{'m': 'hi'}`.
- Not changed (review nits, no decision yet): JSON with a BOM or a non-UTF-8 charset still
  falls back to the text scan. The 4xx paths log `protocol_error` but write no `request` line.
- Local checks: ruff (gate flags) passes, mypy --strict passes (24 files),
  `pytest -q tests/builder tests/test_scan.py tests/test_integration.py` 51 passed.

Round 5 fixes (from rounds/3/review.md, user decision in feedback-1.md: "Parse and scan"):
- **Further deviation from design.md A7 (design.md is locked).** A7 says NaN/Infinity are rejected
  as "not JSON". Now `json.loads` accepts bare `NaN`/`Infinity` (`parse_constant` hook removed,
  `app/scan.py:80-81`), so the decoded strings are scanned like any JSON: a block type gives 403;
  a needed redaction fails to re-encode (`allow_nan=False`) and gives the existing 400
  (`app/scan.py:86-92`); clean or log-only bodies are forwarded byte for byte. The round 3
  "known limit" is gone.
- `tests/builder/test_internal_failures.py`: `ESCAPED_EMAIL` is now really escaped
  (`jane@example.com`, no literal `@`), and a new end-to-end test sends
  `{"m":"jane@example.com","x":NaN}` under `email: block` and checks 403 with zero upstream
  requests.
- Local checks: ruff (gate flags) passes, mypy --strict passes (24 files),
  `pytest -q tests/builder tests/test_scan.py tests/test_risks.py tests/test_integration.py`
  68 passed.

Round 3 fixes (from rounds/2/review.md, user decision: "Reject with 400"):
- **Deviation from design.md A7 (recorded here; design.md is locked).** A7 says a JSON body whose
  re-serialization fails is redacted as plain text. That fallback missed `\u`-escaped values
  (`jane@example.com`), which could even get past `email: block`. Now:
  - re-encode failure after a redaction (`1e999` overflows to infinity, or a lone `\ud800`) gives
    `400 invalid_request` (`app/scan.py:89-94`);
  - JSON too deep to decode or walk (RecursionError) gives `400 invalid_request`
    (`app/scan.py:105-108`);
  - a body that is not JSON at all (`json.JSONDecodeError`, invalid UTF-8, NaN/Infinity) is still
    scanned as text, unchanged (scenario 31).
  `app/server.py:232-233` re-raises `ProxyError` before the fail-open `except Exception`, so the
  400 is sent through the normal error path (Connection: close, protocol_error log, nothing
  upstream).
- Builder tests replaced in `tests/builder/test_internal_failures.py`: escaped email plus `1e999`,
  escaped email plus a lone `\ud800`, deep nesting with an escaped email (all raise `BadRequest`),
  and an end-to-end test with `email: block, ssn: redact` showing a 400 and zero upstream requests.
- (Superseded in round 5: NaN/Infinity bodies are now parsed and scanned as JSON.)

Round 2 fixes (from rounds/1/review.md):
- The CONNECT 200 is now exactly `HTTP/1.1 200 Connection Established\r\n\r\n` (`app/server.py:20`).
  `Content-Length: 0` is gone, as RFC 9110 section 8.6 requires; the test helper was fixed and
  re-locked (`parse_response(..., connect=True)`).
- New `tests/builder/test_internal_ctrl_c.py`: the CLI Ctrl+C path. Cancelling `_run` runs
  `stop()` (listener closed, `active_connections == 0`), and `main()` returns 0 when
  `asyncio.run` raises `KeyboardInterrupt`.
- Nit: the default upstream TLS context now offers ALPN `http/1.1` (`app/server.py:55-58`), as
  design.md Constraints asks for both MITM sides. An injected context is left as it is.

## What was built

The whole `proxy` task from workplan.md, at the workspace root:
- `pyproject.toml`, `uv.lock`: runtime deps cryptography, pydantic, pyyaml. Dev group: ruff, mypy,
  pytest, pytest-asyncio, httpx, types-PyYAML, uvicorn. Also `[project.scripts] dlp-proxy`,
  hatchling packaging `app`, and `asyncio_mode = "auto"`.
- `app/config.py`: pydantic `Config` and `Policy` (`extra="forbid"`, frozen), `load_config`,
  `ConfigError` with one-line reasons, the `DATA_DIR` default for `ca_dir`, and `ai_hosts`
  validation.
- `app/detectors.py`: the exact patterns from design.md, plus the email trade-offs in the
  docstring.
- `app/scan.py`: `inspect_body`, `mask`, JSON or text, recursive key and value redaction, the
  overlap rule, `surrogateescape`, text scan for non-JSON, and 400 for JSON that cannot be fully
  redacted.
- `app/policy.py`: `decide`.
- `app/logs.py`: logger `dlp_proxy` with JSON-line helpers that accept only safe fields.
- `app/http1.py`: head parsing with the 64 KiB limit, body reading (Content-Length, chunked,
  gzip/deflate) under the limit, smuggling checks, `100 Continue`, building the upstream head, and
  streaming the response relay. Also the error envelope.
- `app/mitm.py`: `CertAuthority` (EC P-256 CA, 0600 key, mismatch is an error), and leaf
  `SSLContext`s per host, cached, with ALPN http/1.1.
- `app/server.py`: `ProxyServer` (plain HTTP forwarding, CONNECT tunnel or MITM, the pipeline,
  fail-open, 502 paths, client TLS errors, idle timeouts, graceful stop).
- `app/main.py`: the CLI `main(argv)` and the ASGI gate shim `app`.
- `config.yaml`, `scripts/claude-via-proxy.ps1`, `scripts/claude-via-proxy.sh`, `docs/ssn.md`.
- `tests/builder/test_internal_failures.py`: CA key mismatch, re-encode failure and deep-nesting
  JSON rejected with 400 (escaped email), and the end-to-end no-upstream check.
- `tests/builder/test_internal_ctrl_c.py`: the CLI Ctrl+C path (FR-15).

## Where each invariant and failure mode is handled

- FM-1 fail open: `app/server.py:232` (catches any exception from scan/decide, logs the class name
  only, forwards the original decoded body).
- FM-2 declared length over the limit: `app/http1.py:175` (before reading and before
  `100 Continue`).
- FM-3 chunked body over the limit: `app/http1.py:208` (sum checked at each chunk header).
- FM-4 gzip bomb: `app/http1.py:227` (`decompressobj` with `max_length = limit + 1`).
- FM-5 upstream unreachable: `app/server.py:267` (502, then close). The connection task leaves
  `_conns` in `_on_client`'s `finally`.
- FM-6 upstream TLS failure: `app/server.py:55-58` (verifying context only) and
  `app/server.py:267`.
- FM-7 client distrusts the proxy CA: `app/server.py:305` (`client_tls_error`, close).
- FM-8 no values in logs: `app/logs.py` (helpers take only safe fields; `_error` logs
  `type(exc).__name__`).
- FM-9 no values in the 403: `app/http1.py` `error_response` (constants plus sorted type names).
- FM-10 smuggling: `app/http1.py:163`.
- FM-11 oversized head: `app/http1.py:128` (reader limit `MAX_HEAD`, 431).
- FM-12 backtracking: `app/detectors.py` (anchoring lookbehinds; linear).
- FM-13 one leaf per host: `app/mitm.py:96` (check and insert with no await).
- FM-14 graceful stop: `app/server.py:99` (close the listener, cancel idle keep-alive
  connections, wait up to the grace period, then cancel). The CLI wraps it at `app/main.py:19-26`
  (`finally: stop()`) and `app/main.py:45` (Ctrl+C exits 0).
- FM-15 Content-Length after redaction: `app/http1.py:251` (built from the final bytes).
- FM-16 unsupported encoding: `app/http1.py:173` (415).
- FM-17 streaming relay: `app/http1.py:276` (`relay_body`, drained after each piece).
- FM-18 escaped values: `app/scan.py:92-97` (scans the decoded JSON strings, NaN/Infinity and a
  UTF-8 BOM included); when the redacted JSON cannot be re-encoded, is too deep, has a number
  json.loads refuses, or declares a non-UTF-8 charset, 400 (`app/scan.py:100-106,115-125`),
  never a raw-text fallback. Only JSONDecodeError/UnicodeDecodeError fall back to text.
- Blocked sends nothing upstream: `app/server.py:241` (the 403 comes before any upstream connect).
- Unchanged body is byte-identical: `app/scan.py` returns the input `bytes` object when nothing
  was redacted.

## Decisions and trade-offs

- The CONNECT 200 is exactly `HTTP/1.1 200 Connection Established` with no headers. RFC 9110
  section 8.6 says a server MUST NOT send Content-Length on a 2xx answer to CONNECT.
- A raw body above `max_body_bytes` gets 413 even when it is compressed. This matches design.md's
  rule for a declared Content-Length and keeps memory bounded.
- `deflate` means the zlib wrapper (RFC 9110), not raw deflate. A gzip stream with trailing data
  is rejected with 400.
- Response headers are relayed unchanged (design.md). The proxy closes the client connection
  after a close-delimited response or when either side says `Connection: close`.
- An absolute-form target with userinfo (`user@host`) gets 400, so no value from a URL ends up in
  the log `host` field.
- JSON that cannot be parsed or walked because of deep nesting (RecursionError), or whose
  redaction cannot be re-encoded, is rejected with 400 (round 3, deviation from A7 above).
- Review nits not taken (no requirement asks for them): gzip decompression stays on the event loop
  (bounded at 10 MiB), and `_forward` keeps its parameter list.

## Local check results

- `ruff check --select E,F,W,B,UP,SIM --line-length 100`: passes.
- `mypy --strict app tests`: passes (24 files).
- Round 3: `pytest -q tests/builder/test_internal_failures.py tests/test_scan.py` 22 passed;
  `tests/test_risks.py tests/test_integration.py` 43 passed.
- `pytest -q tests/builder`: 5 passed (round 2). The CONNECT tests
  (`test_api_mitm_leaf_certificate_is_issued_by_proxy_ca`, `test_risk_fm13_*`) and `fm6` pass
  without `Content-Length: 0`.

## Slow tests

- `test_perf_event_loop_responsive_during_large_scan` takes about 2.3 s (by design: a 2 s
  simulated scan).
- `test_risk_fm5_upstream_unreachable_gets_502` takes about 2.1 s. Windows retries a refused TCP
  connect for about 2 s before failing; on Linux it is immediate.
- `test_risk_fm17_streaming_response_not_buffered` takes about 1.6 s (the mock pauses 1.5 s).
