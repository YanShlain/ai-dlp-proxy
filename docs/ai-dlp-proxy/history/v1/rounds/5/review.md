VERDICT: CHANGES

Round 5 review of the `proxy` service (backend, storage none, deploy local, layout new). The round 3
blocker is fixed in the code: bare `NaN`/`Infinity` are now parsed, and their decoded strings are
scanned (`app/scan.py:80-81`). I checked this with a real `@` escape: `counts={'email': 1}`.
Two findings block:

1. **Duplicate JSON keys get past the scan (same bug class as rounds 2-5).** `json.loads` keeps
   only the last value of a repeated key, so the earlier values are never scanned. When nothing
   else is redacted, the original bytes go out byte for byte. I reproduced it:
   `{"m":"jane@example.com","m":"hi"}` as `application/json` with `email: redact` (or `block`)
   gives `counts={}`, and `inspect_body` returns the input unchanged. The email reaches upstream,
   and a literal `@` gets through as well as an escaped one. This breaks the user's rule "we
   should not forward anything unscanned" (answers-1.md, answer 3).
2. **The round 5 builder test cannot fail, and the build file claims it was fixed.**
   `ESCAPED_EMAIL` in `tests/builder/test_internal_failures.py:26` still holds a literal `@` (I
   checked the bytes with `od -c`: `j a n e @ e x a m p l e`). Before round 5, a NaN body fell
   back to the text scan, and that scan finds a literal `@`. So
   `test_internal_json_with_nan_is_scanned_and_blocked` passes with or without the round 5 fix.

## Checklist

1. **Contract**: The CLI, config keys, Python interfaces, error envelope, status table, log shapes and CONNECT reply match design.md (`app/main.py:29-47`, `app/config.py:34-83`, `app/http1.py:38-89`, `app/logs.py`, `app/server.py:20`). Known drift: design.md A7 and "Body handling" still say "NaN and Infinity rejected" and "redacted as plain text instead". The code follows the user's later decisions (400 in round 3, "Parse and scan" in feedback-1.md), but requirements.md's Change log still says "(none)". The spec writer should record both decisions. Not a MISREAD: the code does what the user asked.
2. **Hot path**: I derived it myself. Per request: one head read (at most 64 KiB), one body read (at most 10 MiB decoded, gzip/deflate inline and bounded), the scan inline below 64 KiB and in `asyncio.to_thread` from 64 KiB up (`app/server.py:220-228`), `decide()`, one new upstream TCP connection (plus TLS on MITM), one write, a streamed relay and one log line. There is no file I/O, except one temp-dir write the first time a MITM host is seen (`app/mitm.py:135-139`). No SLA was agreed (NFR-1/2). The FR-7 responsiveness test passes. Matches the claims.
3. **Invariants under concurrency**: Storage is none. The leaf cache does check and insert with no await (`app/mitm.py:96-100`). `_conns` and `_idle` change only on the loop thread. Block is decided before any upstream connect (`app/server.py:243-247`). Content-Length is built from the final bytes (`app/http1.py:240-252`). All hold. Exception: the "nothing unscanned is forwarded" invariant is broken by duplicate JSON keys (finding 1). That is a scan gap, not a concurrency issue.
4. **Trust boundaries**: Framing and smuggling (`app/http1.py:161-167`), head size, chunk syntax, the encoding whitelist, header bytes, the CONNECT target, userinfo and config are validated. Error bodies are built from constants, and logs carry class names only. **Finding 1 (blocking):** `app/scan.py:81` drops the values of repeated keys. Fix: parse with an `object_pairs_hook` that keeps every pair (for example `object_pairs_hook=lambda pairs: _Pairs(pairs)`, a `list` subclass), and in `walk` scan every key and value of a `_Pairs` and rebuild the dict (`{self.text(k): self.walk(v) for k, v in obj}`, so the later key still wins, as FR-8 says). Add a builder test with an escaped email in the first of two equal keys, under `block`: expect 403 and nothing upstream.
5. **Protocol semantics**: Hop-by-hop headers and the headers named in `Connection` are stripped. `100 Continue` is sent only after the limit and encoding checks (`app/http1.py:171-177`). Interim 1xx responses are relayed. HEAD/1xx/204/304 get no body. A close-delimited response closes the client connection. The CONNECT 2xx has no Content-Length, and every error has `Connection: close` (A6). Correct.
6. **UI states**: n/a (backend).
7. **No test gaming**: No hard-coded outputs, no branches on test inputs, no test-only paths (the gate shim is approved as A2). **Finding 2:** the NaN builder test (`tests/builder/test_internal_failures.py:67-80`) and the "escaped" re-encode and depth tests (`:29-46`) use a literal `@`, so they do not exercise the escape path they describe. Change line 26 to `ESCAPED_EMAIL = rb'"jane@example.com"'`, then check that the NaN test fails when `parse_constant` rejection is put back. Nothing is left out beyond plan.md's `## Skipped`. Docker, metrics, other encodings and production DLP features are listed there, but marked "proposed: ask the interviewer" (see Nits).
8. **Failure modes covered**: FM-1..FM-18 each have a `test_risk_*` (FM-12 at `tests/test_detectors.py:111`). I read each one against the code. Each uses its FM's Trigger and would fail without the protection: FM-6 would get 200 if verification were off, FM-13 compares serials, FM-2 checks for no `100` before the 413, FM-18 uses real `\u` escapes, and FM-1 would see a closed connection without fail-open. No DISPUTE.
9. **Simplicity (karpathy)**: About 1,100 lines in the nine planned modules. No speculative options, abstractions or extra dependencies. The builder stayed in its own files (`app/`, `scripts/`, `config.yaml`, `docs/ssn.md`, `tests/builder/`, `pyproject.toml`, `uv.lock`). The README is still the template, which is expected: the explainer writes it at the report stage (workplan).
10. **Readability for an interview**: Clear names, with short comments at each invariant. No dead code. The `ESCAPED_EMAIL` name and comment ("no literal `@` in the bytes") are false, and an interviewer would catch that. Nothing is over the test-time budget (163 passed in 15.75 s).

## Independent check
| What the brief or an answer asks | In requirements.md? | Met by the code? (path:line) |
|---|---|---|
| Listen on a configurable port, default 127.0.0.1:3636 | FR-1 | yes, `app/config.py:36-37`, `app/server.py:73-81` |
| Forward plain HTTP | FR-2 | yes, `app/server.py:188-200`, `app/server.py:249-281` |
| CONNECT: MITM for configured AI hosts, tunnel others untouched | FR-3 | yes, `app/server.py:298-309` (MITM), `app/server.py:311-332` (raw pipe) |
| Handle concurrent clients | FR-1, NFR-3 | yes, one task per connection, `app/server.py:119-130` |
| One detector function per type returning type, offsets, value | FR-5, FR-6 | yes, `app/detectors.py:28-47` |
| Email: practical pattern, explain trade-offs | FR-5 | pattern yes (`app/detectors.py:17-20`); trade-offs in the module docstring (`app/detectors.py:1-8`), README comes at the report stage |
| SSN AAA-GG-SSSS; reject impossible numbers (answer 2) | FR-6 | yes, `app/detectors.py:21-24` |
| SSN document with an official link (answer 2) | FR-19 | yes, `docs/ssn.md` (SSA randomization link) |
| Fast on multi-MB bodies without blocking the loop | FR-7 | yes, `asyncio.to_thread` from 64 KiB up, `app/server.py:223-228`; linear patterns |
| JSON: scan string values, keep valid JSON | FR-8 | mostly; `app/scan.py:63-93`. **Values of repeated keys are not scanned (finding 1)** |
| Scan everything, incl. keys (answer 4) | FR-8, Clarification 8 | yes for keys, `app/scan.py:68-70`; duplicates excepted (finding 1) |
| Scan the decoded string (answer 8) | FR-8, Clarification 11 | yes, `app/scan.py:81-83` |
| NaN/Infinity: parse and scan (feedback-1) | not recorded (Change log "(none)") | yes, `app/scan.py:80-81`; verified with a real `@` escape |
| Otherwise UTF-8 text | FR-8 | yes, `app/scan.py:109-113` (surrogateescape) |
| Fix Content-Length after changes | FR-9 | yes, `app/http1.py:240-252` |
| Forward chunked bodies correctly | FR-9 | yes, decoded then re-sent with Content-Length, `app/http1.py:198-223` |
| Config file sets redact/block/log per type; YAML (answer 1) | FR-10 | yes, `app/config.py:43-83` |
| Block beats redact beats log | FR-10 | yes, `app/policy.py:11-19` |
| 403 with types, never values, Anthropic-style envelope (answer 7) | FR-11 | yes, `app/http1.py:75-89`, `app/server.py:243-247` |
| Proxy never starts without a complete policy; missing file is an error (answer 6) | FR-10 | yes, `app/config.py:60-83`, `app/main.py:35-47` |
| Over-limit body gets 413, never forwarded unscanned, configurable 10 MB (answer 3) | FR-16 | yes, `app/http1.py:174-175,207-208,226-237`; config `max_body_bytes` |
| Request bodies only (answer 5) | FR-2/3, Assumptions | yes, only `body.data` is scanned, `app/server.py:216-237` |
| Logs: type, count, host, masked hint only | FR-12 | yes, `app/logs.py`, `app/scan.py:22-26,40-44` |
| Fail open on inspection crash, log the error | FR-13 | yes, `app/server.py:234-237` |
| Close failed upstream handshakes cleanly | FR-14 | yes, `app/server.py:267-271`, `finally` at `:282-284` |
| Clean shutdown on Ctrl+C | FR-15 | yes, `app/server.py:99-115`, `app/main.py:19-26,45-46` |
| pytest detector unit tests plus an integration test to a mock | FR-17 | yes, `tests/test_detectors.py`, `tests/test_integration.py` |
| Claude Code demo, TLS verification on | FR-18 | scripts yes (`scripts/claude-via-proxy.ps1`, `.sh`); the user runs it live |
| Latency / perf tests out of scope (N4, N5) | NFR-1, NFR-2 | yes, only the FR-7 responsiveness test |

## Builder claims
| Claim in a build file | True? (path:line) |
|---|---|
| NaN/Infinity now parsed and scanned like JSON (round 5) | true, `app/scan.py:80-81`; verified with `@` (counts `{'email': 1}`) |
| "`ESCAPED_EMAIL` is now really escaped (`jane@example.com`, no literal `@`)" | **false**: `tests/builder/test_internal_failures.py:26` holds a literal `@` (byte check), so the NaN test passes with or without the fix |
| Re-encode failure after redaction gives 400, never raw-text fallback | true, `app/scan.py:86-92`; `ProxyError` re-raised before fail-open, `app/server.py:232-233` |
| RecursionError gives 400 | true, `app/scan.py:101-106`; also in a worker thread (I checked a 100k-deep body via `to_thread`: BadRequest, no crash) |
| FM-1 fail open forwards the original decoded body, logs class name only | true, `app/server.py:234-237`, `app/logs.py:226-228` |
| FM-2 declared length over limit rejected before reading and before 100 Continue | true, `app/http1.py:174-177` |
| FM-3 chunked sum checked at each chunk header | true, `app/http1.py:207-208` |
| FM-4 gzip bomb bounded by `max_length = limit + 1` | true, `app/http1.py:226-237` |
| FM-6 upstream TLS always verified | true, `app/server.py:55-58`; no `CERT_NONE` anywhere in `app/` |
| FM-10 smuggling checks | true, `app/http1.py:161-167` |
| FM-13 cache check-and-insert with no await | true, `app/mitm.py:93-100` |
| FM-14 graceful stop: close listener, cancel idle, wait grace, cancel | true, `app/server.py:99-115` |
| Blocked sends nothing upstream | true, `app/server.py:243-247` precedes `open_connection` at `:254` |
| Unchanged body is byte-identical | true, `app/scan.py:84-85,111-112`, but for duplicate keys this also means the unscanned bytes go out (finding 1) |

## Critical logic to audit
1. `app/scan.py:79-93` - `_inspect_json` parses with `json.loads`, walks keys and values, and returns the original bytes when nothing changed. Check what `json.loads` throws away. **Flaw:** for a repeated key, only the last value is kept and scanned, but the original bytes (holding the earlier values) are forwarded. `{"m":"jane@example.com","m":"hi"}` goes out unscanned even under `block`. Fix it with an `object_pairs_hook` that keeps every pair (Checklist 4).
2. `app/server.py:220-247` - the pipeline: scan (inline or in a thread), `ProxyError` re-raised (fail closed for JSON that cannot be redacted), any other exception fails open with the original body, then block before any upstream connect. Be ready to explain why a 400 from the scanner must not be caught by fail-open, and why `except Exception` (not `BaseException`) is right here. Looks right. Small point: under `email: block, ssn: redact`, a body that also holds `1e999` gets 400, not 403, because the scan raises before `decide()`. Nothing leaks.
3. `app/http1.py:149-190,198-237` - `read_body`: the smuggling checks, the declared limit before `100 Continue`, the chunk sum at each chunk header, and `decompressobj(...).decompress(raw, limit + 1)` with the `eof`/`unused_data` checks. Check that no path returns bytes that were not fully decoded. Looks right. gzip decoding runs on the loop, but it is bounded at 10 MiB.
4. `app/mitm.py:93-100` - leaf `SSLContext` cache. Check and insert with no await; `_make_context` is fully synchronous (temp files included). Looks right. The temp-file write blocks the loop for a few ms once per host, which is acceptable (A9).
5. `app/server.py:99-115,141-151` - graceful stop. It closes the listener, cancels connections idle in `read_request_head`, waits up to the grace period, then cancels the rest. Looks right. In theory a request head that completes just as `stop()` cancels the idle task is lost, but the client sees a closed connection and nothing is forwarded half-scanned.

## Nits
- `_inspect_json` falls back to the raw-text scan for any JSON that does not parse as UTF-8, for example a UTF-8 BOM prefix or `charset=utf-16`. `\u` escapes are then not decoded, so `﻿{"m":"jane@example.com"}` is forwarded unscanned (I reproduced it). The same holds for `text/plain` bodies that contain JSON. Strict upstreams (Anthropic) reject these, but it is the same class as finding 1. Mention it in the deep dive, or ask the user whether a declared-JSON body that does not parse should get 400.
- 400/413/415/431/501 paths log `protocol_error` but no `request` line, whereas NFR-8 says one line per request.
- `app/scan.py:9` imports `BadRequest` from the HTTP layer into the pure scan module. A local `ScanRejected` mapped to 400 in `server.py` would keep `scan.py` free of HTTP.
- `_forward` takes 9 parameters (`app/server.py:202-213`). A small `Target` tuple (host, port, tls, path, authority) would read better.
- plan.md `## Skipped`: Docker, the metrics/health endpoint, encodings other than gzip/deflate, and production DLP features are still "proposed: ask the interviewer". Confirm them aloud.
- Slowest tests (all within budget): `test_risk_fm14_graceful_shutdown_with_requests_in_flight` 3.38 s, `test_perf_event_loop_responsive_during_large_scan` 2.43 s.
