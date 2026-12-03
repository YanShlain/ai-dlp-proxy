VERDICT: CHANGES

Round 3 review of the `proxy` service (backend, storage none, deploy local, layout new). The
round 2 blocker is fixed: a parsed JSON body whose redaction cannot be re-encoded (`1e999`, a lone
`\ud800`) or that is too deep (RecursionError) now gets 400 (the user chose "Reject with 400")
instead of the raw-text fallback (`app/scan.py:88-94`, `app/scan.py:105-108`). One finding of the
same kind is still open. A JSON body with a bare `NaN`/`Infinity` is still sent to the raw-text
scan, so a `\u`-escaped email or SSN in it is forwarded unscanned, even under `block`. The builder
lists this as a "known limit". It is a two-line fix (Required changes 1).

## Checklist

1. **Contract**: Matches design.md for the CLI (exit codes 0 and 2, `app/main.py:29-47`), the config keys and bounds (`app/config.py:34-56`), the Python interfaces, the error envelope and status table (`app/http1.py:38-89`), the log line shapes (`app/logs.py:15-65`) and the CONNECT reply (`app/server.py:20`). Known deviation: design.md A7 still says "redact as plain text", but the code answers 400. The user decision is recorded only in build-proxy.md, because design.md is locked. The spec writer should add one line to A7. One edge case: under `email: block, ssn: redact`, a body that also holds `1e999` gets 400, not 403. The scan raises before `decide()` runs (`app/scan.py:94`, `app/server.py:232-233`). Nothing leaks, so this is a nit, but the candidate should be ready to explain it.
2. **Hot path**: I derived it myself. Each request does one head read (at most 64 KiB) and one body read (at most 10 MiB decoded). gzip/deflate decoding runs inline on the loop. The scan runs inline below 64 KiB and in `asyncio.to_thread` from 64 KiB up (`app/server.py:223-228`). Then one new upstream TCP connection (plus TLS on the MITM path), one write, a streamed relay and one log line. There is no per-request file I/O, except one temp-dir write per new MITM host (`app/mitm.py:135-139`). No latency SLA was agreed (NFR-1, NFR-2), and the FR-7 responsiveness test passes. This matches the claims.
3. **Invariants under concurrency**: There is no storage. The leaf-context cache checks and inserts with no await in between (`app/mitm.py:96-100`). `_conns` and `_idle` change only on the loop thread (`app/server.py:119-151`). A blocked request is decided before any upstream connect (`app/server.py:243-247`). Content-Length is built from the final bytes (`app/http1.py:240-252`). All of these hold.
4. **Trust boundaries**: Framing, smuggling (CL+TE, a TE other than chunked, differing CLs), head size, chunk-size syntax, the encoding whitelist, header bytes (no CR, LF or NUL), CONNECT `host:port`, userinfo and config are all validated (`app/http1.py:110-190`, `app/server.py:23-48,188-196`). Error bodies use constants only, and logs carry class names only. **Finding (blocking):** `_inspect_json` rejects `NaN`/`Infinity` through `parse_constant=_reject_constant` (`app/scan.py:74-75,84`). That `ValueError` lands in `except ValueError: pass` (`app/scan.py:109-110`), and the body is then scanned as raw text. The raw text never decodes `@`. I reproduced it: `{"m":"jane@example.com","x":NaN}` as `application/json` gives `counts={}` and the body is forwarded byte for byte, so `email: block` does not block. Python's `json` and other lenient upstream parsers accept `NaN`. This breaks "never forward anything unscanned" (answer 3) and "scan the decoded string" (answer 8), and it is the same class of bug as the round 2 blocker.
5. **Protocol semantics**: Hop-by-hop headers and the headers named in `Connection` are stripped (`app/http1.py:242`). `100 Continue` is sent only after the limit and encoding checks (`app/http1.py:171-177`). Interim 1xx responses are relayed (`app/server.py:264-266`). HEAD, 1xx, 204 and 304 get no body (`app/http1.py:284`). A close-delimited response closes the client connection. Keep-alive works. The CONNECT 2xx has no Content-Length. Every proxy error carries `Connection: close` and closes the connection (A6). Correct.
6. **UI states**: n/a (backend).
7. **No test gaming**: There are no hard-coded outputs, no branches on test inputs and no test-only paths (the gate shim is approved as A2). The builder tests cover the CA mismatch, the re-encode and depth 400s, an end-to-end "nothing upstream" check and the CLI Ctrl+C path. **Finding:** round 2 asked for an escaped email in the builder tests, but `ESCAPED_EMAIL = rb'"jane@example.com"'` (`tests/builder/test_internal_failures.py:26`) is a literal `@`, not `@`. The tests still reach the 400, but they do not show what their comments claim ("the escaped email must not leave the machine"). No builder test covers the NaN path from item 4. Nothing is skipped that plan.md's `## Skipped` does not list.
8. **Failure modes covered**: FM-1..FM-18 each have a `test_risk_*` (FM-12 is at `tests/test_detectors.py:111`). I read each one against the code: each uses its FM's Trigger and would fail without its protection. FM-6 would pass with 200 if verification were off, FM-13 compares serials (it would fail without the cache), FM-2 checks for no `100` before the 413, and FM-18 uses real `\u` escapes. No DISPUTE.
9. **Simplicity (karpathy)**: About 1,100 lines across the nine planned modules, with no speculative options, abstractions or extra dependencies. The builder stayed in its own files (`app/`, `scripts/`, `config.yaml`, `docs/ssn.md`, `tests/builder/`, `pyproject.toml`, `uv.lock`). `AGENTS.md` and the `@AGENTS.md` line in `CLAUDE.md` come from the factory. The README is still the template. That is expected: the explainer rewrites it at the report stage (workplan).
10. **Readability for an interview**: Clear names, with short comments at each invariant (fail-open, block before connect, no await in the cache, `max_length`). No dead code. The misnamed `ESCAPED_EMAIL` (item 7) would confuse an interviewer. Nothing is over the test-time budget (162 passed in 18.4 s).

## Independent check
| What the brief or an answer asks | In requirements.md? | Met by the code? (path:line) |
|---|---|---|
| Listen on a configurable port, default 127.0.0.1:3636 | FR-1 | yes, `app/config.py:36-37`, `app/server.py:75-81` |
| Forward plain HTTP | FR-2 | yes, `app/server.py:188-200`, `app/server.py:249-281` |
| CONNECT: MITM for the configured AI hosts, tunnel the rest untouched | FR-3 | yes, `app/server.py:298-309` (MITM), `app/server.py:311-332` (raw pipe) |
| Handle concurrent clients | FR-1, NFR-3 | yes, one task per connection, `app/server.py:119-130` |
| One detector function per type, returning type, offsets and value | FR-5, FR-6 | yes, `app/detectors.py:35-47` |
| Email: a practical pattern, with the trade-offs explained | FR-5 | the pattern yes, `app/detectors.py:17-20`. The trade-offs are in the module docstring, `app/detectors.py:1-8`. The README still has to carry them (report stage) |
| SSN in AAA-GG-SSSS form | FR-6 | yes, `app/detectors.py:21-24` |
| Fast on multi-MB bodies without blocking the event loop | FR-7 | yes for the scan, `app/server.py:223-228`. gzip decoding (bounded at 10 MiB) still runs on the loop, `app/http1.py:190` |
| JSON: scan string values and keep the body valid JSON | FR-8 | yes, `app/scan.py:63-71,83-95` |
| Otherwise treat the body as UTF-8 text | FR-8 | yes, `app/scan.py:111-115` |
| Fix Content-Length after changes | FR-9 | yes, `app/http1.py:240-252` |
| Forward chunked bodies correctly | FR-9 | yes: de-chunked and re-sent with a Content-Length, `app/http1.py:198-223` |
| The config sets redact, block or log per type | FR-10, FR-11 | yes, `app/config.py:22-27`, `app/scan.py:11`, `app/server.py:243-247` |
| block beats redact, and redact beats log | FR-10 | yes, `app/policy.py:11-19`. The exception: unencodable JSON gets 400 before the policy runs (item 1) |
| 403 with the data types found, never the values | FR-11 | yes, `app/http1.py:75-89`, `app/server.py:245` |
| Never log values: only type, count, host and a masked hint | FR-12 | yes, `app/logs.py:23-65`, `app/scan.py:22-26` |
| Fail open on an inspection crash, and log the error | FR-13 | yes, `app/server.py:234-237` |
| Close failed upstream handshakes cleanly | FR-14 | yes, `app/server.py:267-271,282-284` |
| Shut down cleanly on Ctrl+C | FR-15 | yes, `app/main.py:19-26,45-46`, `app/server.py:99-115` |
| pytest detector unit tests, plus an integration test through the mock | FR-17 | yes, `tests/test_detectors.py`, `tests/test_integration.py` |
| Claude Code demo with HTTPS_PROXY and NODE_EXTRA_CA_CERTS, verification left on | FR-18 | the helper scripts yes, `scripts/claude-via-proxy.ps1`, `scripts/claude-via-proxy.sh`. The README steps come at the report stage |
| "If you leave something out, tell us how you'd build it" | Notes, design Scaling | for the README at the report stage |
| Answer 1: YAML config | FR-10 | yes, `app/config.py:75` (`safe_load`) |
| Answer 2: reject impossible SSNs, plus a doc with an official link | FR-6, FR-19 | yes, `app/detectors.py:21-24`, `docs/ssn.md` |
| Answer 3: never forward anything unscanned; 413 over the limit; default 10 MB, configurable | FR-16 | the limit yes, `app/http1.py:174-175,207-208,226-237`, `app/config.py:40`. **Gap:** JSON with NaN/Infinity is sent to the raw-text scan, so `\u`-escaped values go out unscanned, `app/scan.py:74-75,84,109-110` |
| Answer 4: scan everything (keys too) | FR-8 | yes, `app/scan.py:70` |
| Answer 5: request bodies only | FR-2, Assumptions | yes, only the body is scanned, `app/server.py:220-237` |
| Answer 6: every type listed; a missing file is a startup error | FR-10 | yes, `app/config.py:22-27,69-71`, `app/main.py:42-44` |
| Answer 7: the type list inside an Anthropic-style error envelope | FR-11 | yes, `app/http1.py:75-89` |
| Answer 8: scan the decoded string | FR-8 | yes for strict JSON, `app/scan.py:84`. Not for JSON with NaN/Infinity (see the answer 3 row) |
| N4 latency out of scope; N5 no performance tests | NFR-1, NFR-2 | yes, only the responsiveness check, `tests/test_perf.py` |

## Builder claims
| Claim in a build file | True? (path:line) |
|---|---|
| Re-encode failure after a redaction gives 400 `invalid_request` | true, `app/scan.py:88-94` |
| JSON too deep (RecursionError) gives 400 | true, `app/scan.py:105-108` |
| ProxyError is re-raised before the fail-open `except Exception`, so nothing goes upstream | true, `app/server.py:232-233` |
| "Builder tests ... escaped email plus `1e999`, escaped email plus a lone `\ud800`, deep nesting with an escaped email" | **false**: `ESCAPED_EMAIL` is the literal `"jane@example.com"`, `tests/builder/test_internal_failures.py:26` |
| End-to-end test: `email: block, ssn: redact` gives 400 and zero upstream requests | true, `tests/builder/test_internal_failures.py:49-64`. Round 2 asked that `email: block` "still blocks". The test asserts 400, not 403 (item 1) |
| "Known limit ... NaN/Infinity ... a `\u`-escaped value in such a body is not detected" | true as described, but it is a bypass of the user's rule, not an accepted limit (item 4) |
| FM-1 fail-open logs only the class name and forwards the original decoded body | true, `app/server.py:234-237`, `app/logs.py:47-49` |
| FM-2 / FM-3 / FM-4 limit checks before reading, at each chunk header, and `max_length = limit + 1` | true, `app/http1.py:174-175`, `app/http1.py:207-208`, `app/http1.py:226-237` |
| FM-6 / NFR-6: only verifying upstream contexts | true, `app/server.py:55-58`. No `CERT_NONE` anywhere. An injected context is not checked to verify (a nit) |
| FM-10 smuggling gets 400 | true, `app/http1.py:161-167` |
| FM-13 cache with no await between check and insert | true, `app/mitm.py:96-100` |
| FM-14 graceful stop: close, cancel idle connections, wait for the grace period, then cancel | true, `app/server.py:99-115`, `app/main.py:19-26` |
| FM-15 Content-Length from the final bytes | true, `app/http1.py:249-251` |
| Block sends nothing upstream | true, `app/server.py:243-247` comes before `open_connection` at `app/server.py:254` |
| An unchanged body is byte-identical | true, `app/scan.py:87-88,113-114` |

## Critical logic to audit
1. `app/scan.py:74-75,84,109-110` - JSON vs text selection. A parse `ValueError` (including the custom NaN/Infinity rejection) silently falls back to the raw-text scan. - Explain why a body that was never decoded is safe to scan as text, and when that is not true. - **Flaw:** NaN/Infinity bodies are valid for lenient upstream parsers, and the text scan misses `@`/`-` escapes, so `block` is bypassed (reproduced). The same reasoning applies to a JSON payload sent as `text/plain`. That case is a design scope limit (content-type based); be ready to name it.
2. `app/scan.py:83-95` with `app/server.py:220-237` - The scan redacts before the policy decides. A re-encode failure raises `BadRequest` before `decide()` sees the counts. - Explain the order "scan and redact, then decide" and why fail-closed here is not fail-open (FR-13). - Edge flaw: a block-type finding plus `1e999` gives 400 instead of 403 (no leak).
3. `app/http1.py:149-190,198-237` - `read_body`: smuggling checks, the declared-length 413 before `100 Continue`, the chunk-sum check at each chunk header, and `decompressobj(max_length=limit+1)`. - Check that only fully decoded bytes ever reach the pipeline (invariant "nothing unscanned is forwarded"). - Looks right. Small point: for gzip the limit is also applied to the compressed length, so a compressed body slightly bigger than its decoded form at the limit gets 413 (documented by the builder).
4. `app/server.py:243-284` - Block before connect, one upstream connection per request, 502 on connect, TLS or head failure, and `up_writer.close()` in `finally`. - Check that no path writes to upstream before `decide()`, and that a mid-body relay failure closes both sides. - Looks right.
5. `app/mitm.py:93-100` and `app/server.py:52-58` - Leaf cache check-and-insert with no await (NFR-5). Upstream TLS is always verified (NFR-6). - Be ready to explain why the single event loop makes this race-free, and that an injected `upstream_ssl` is trusted to verify. - Looks right. Nit: an `assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname` on an injected context would enforce design.md's "must verify".

## Required changes
1. Close the NaN/Infinity bypass in `app/scan.py`: delete `_reject_constant` (lines 74-75) and the `parse_constant=_reject_constant` argument (line 84). Python's `json.loads` then decodes `NaN`/`Infinity` and the strings get scanned on their decoded values. With no redaction, the original bytes go out unchanged and the counts drive block and log correctly. With a redaction, `json.dumps(..., allow_nan=False)` raises `ValueError`, and the existing 400 path (`app/scan.py:92-94`) applies, as the user decided. I checked that `{"m":"jane@example.com","x":NaN}` then gives `counts={"email":1}`. No locked test relies on NaN going to text. The spec writer should update the A7 line in design.md ("NaN and Infinity rejected") to match.
2. In `tests/builder/test_internal_failures.py:26`, make `ESCAPED_EMAIL` really escaped: `rb'"jane@example.com"'`. Add one case for item 1: `{"m":"jane@example.com","x":NaN}` with `email: block` must get 403 and send nothing upstream.

## Nits
- Block-type finding plus an unencodable redaction gives 400, not 403 (item 1). If wanted, `_inspect_json` could return the counts and let the server answer 403 when `decide()` says block, before reporting the 400.
- gzip/deflate decompression (up to 10 MiB) runs on the event loop (`app/http1.py:226-237`). It could share the `to_thread` offload.
- `_forward` takes 9 parameters (`app/server.py:202-213`). A small request-context dataclass would read better.
- The `protocol_error` host is `""` for plain-HTTP errors (`app/server.py:126,157`).
- The README is still the template. The explainer must add the email trade-offs, the key-collision rule (FR-8), the exact-match AI-host limit, the A7 deviation (400), the demo steps and "what we'd build next".
