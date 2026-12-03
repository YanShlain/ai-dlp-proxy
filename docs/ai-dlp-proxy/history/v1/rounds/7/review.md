VERDICT: PASS

Round 7 review of the `proxy` service (backend, storage none, deploy local, layout new). The round 6
blocker is fixed. In `inspect_body`, only `json.JSONDecodeError` and `UnicodeDecodeError` fall back
to the text scan now (`app/scan.py:120-121`). Any other `ValueError` and `RecursionError` give 400
(`app/scan.py:122-125`). Pass 1 found no new blocking problem. What is left is documentation drift
and small protocol nits, listed below.

## Checklist

1. **Contract**: The CLI, config keys, Python interfaces, error envelope, status table, log shapes and CONNECT reply match design.md (`app/main.py:19-47`, `app/config.py:34-83`, `app/http1.py:38-89`, `app/logs.py`, `app/server.py:20`). There is known drift that does not block. design.md "Body handling" (line 328: "NaN and Infinity rejected") and A7 (text fallback when re-encoding fails) are stale. The code follows the user's decisions instead: round 3 gives 400, and feedback-1 says "Parse and scan". Round 7 adds a new 400 for declared JSON with a non-UTF-8 `charset` (`app/scan.py:115-117`) and decodes JSON with `utf-8-sig`. The builder calls this a user decision, but no job file records it (see Builder claims). The spec writer should record all three decisions in requirements.md's Change log (still "(none)") and in design.md.
2. **Hot path**: I derived it myself. Per request: one head read (at most 64 KiB), one body read (at most 10 MiB decoded; gzip/deflate inflated inline and bounded to limit + 1, `app/http1.py:226-237`), and a scan. The scan runs inline below 64 KiB and in `asyncio.to_thread` from 64 KiB up (`app/server.py:223-228`). Then `decide()`, one new upstream TCP connection (plus TLS on MITM), one write, a streamed relay and one log line. The only file I/O is the temp-dir write the first time a MITM host is seen (`app/mitm.py:135-139`). No latency SLA was agreed (NFR-1/2), and the FR-7 responsiveness test passes. This matches the claims. Nit: gzip inflation of up to 10 MiB runs on the event loop.
3. **Invariants under concurrency**: The one shared mutable structure is the leaf-context cache. It does get-or-create with no `await` (`app/mitm.py:93-100`), and FM-13 proves one serial for 10 concurrent clients. The connection sets `_conns`/`_idle` are touched only on the loop thread. The block decision comes before any upstream connect (`app/server.py:243-247`). There is no storage, so no JSON-file question.
4. **Trust boundaries**: Server-side checks are in place: request line and header token syntax and control characters (`app/http1.py:110-139`); the 64 KiB head limit through the reader limit (`app/server.py:79`, `app/http1.py:128-129`); smuggling checks (`app/http1.py:161-167`); a limit before the body is read and before 100 Continue (`:174-177`); chunked sums (`:207`); a bounded inflate (`:226-237`); an encoding whitelist (`:171-173`); and CONNECT `host:port` with a 1-65535 port and no userinfo (`app/server.py:23-48`). Config goes through `safe_load` plus pydantic `extra="forbid"`. Logs carry only class names and masked hints (`app/logs.py:243-245`). Error bodies are built from constants (`app/http1.py:75-89`). Not blocking: the JSON-vs-text choice trusts the client's `Content-Type` header (design.md says so). A JSON body labelled `text/plain`, or sent with two `Content-Type` headers (`application/json, text/plain`), gets the text scan, so a `@`-escaped email passes (reproduced). This only matters against a hostile client, not against accidental leaks from Claude Code. See Critical logic 1.
5. **Protocol semantics**: The status codes match the table. The CONNECT 200 has no Content-Length (RFC 9110 8.6). 1xx answers are relayed and looped (`app/server.py:264-266`). There is no body for HEAD/1xx/204/304. Keep-alive is closed after a close-delimited response or `Connection: close` on either side (`:285-290`). Hop-by-hop headers and the headers that `Connection` names are stripped (`app/http1.py:242-248`). Nits: `Connection: host` strips Host, and no Host is re-added (`:246-248`, reproduced). An HTTP/1.0 client can get a chunked response relayed as is. A negative upstream `Content-Length` relays no body and keeps the connection alive.
6. **UI states**: n/a (backend).
7. **No test gaming**: There are no hard-coded outputs, no branches on test inputs and no test-only paths. The only test seam is the design-mandated `scan.inspect_body` lookup (`app/server.py:222`). Builder tests cover the paths the locked tests can't reach: CA key mismatch, JSON that can't be re-encoded, deep nesting, NaN, BOM, non-UTF-8 charset, a huge integer, repeated keys and Ctrl+C. Gap (nit): the CA key file mode 0600 has no test. plan.md `## Skipped` marks four items "proposed: ask the interviewer": Docker, metrics/health, production DLP features and other encodings. The interviewer should confirm them, and the README must explain how they would be built (brief: "tell us how you'd build it").
8. **Failure modes covered**: FM-1..FM-18 each have a `test_risk_fm<N>_*`, with FM-12 in `test_detectors.py`. Each one follows its Trigger, and I read each against the code: removing the protection makes it fail (for example, without the cache FM-13 gets different serials, and without the per-chunk check FM-3 times out). No DISPUTE.
9. **Simplicity (karpathy)**: Nine flat modules and about 1,260 lines of app code for a TLS-MITM proxy. There is no speculative option and no dependency beyond the design. Builders stayed inside their owned files (README/AGENTS/CLAUDE untouched by the builder; README is still the template and is written at the report stage). Small layering nit: `scan.py` imports `BadRequest` from `http1`.
10. **Readability for an interview**: Names are clear, and the comments sit at the invariants (`mitm.py:94-95`, `http1.py:163,175,208,227,249`, `server.py:233-235,244`). There is no dead code. `_forward` takes 9 parameters, a nit. No test is over the time budget (169 passed in 19 s).

## Independent check

| What the brief or an answer asks | In requirements.md? | Met by the code? (path:line) |
|---|---|---|
| Listen on a configurable port, default 127.0.0.1:3636 | FR-1 | yes, `app/config.py:176-177`, `app/server.py:75-81` |
| Forward plain HTTP | FR-2 | yes, `app/server.py:188-200` |
| CONNECT: MITM for configured AI hosts, tunnel others untouched | FR-3 | yes, `app/server.py:294-332` |
| Handle concurrent clients | FR-1, NFR-3 | yes, a task per connection; test with 20 parallel requests |
| One detector function per type returning type, offsets, value | FR-5, FR-6 | yes, `app/detectors.py:30-47` |
| Email: practical pattern, explain the trade-offs | FR-5 | the pattern is yes (`app/detectors.py:20-23`). The trade-offs are in the docstring (`:3-9`); README pending at the report stage |
| SSN AAA-GG-SSSS | FR-6 | yes, `app/detectors.py:25-27` |
| Fast on multi-MB bodies without blocking the loop | FR-7 | yes, `app/server.py:223-228`, linear patterns (FM-12) |
| JSON: scan string values, keep valid JSON | FR-8 | yes, `app/scan.py:63-72,92-107` |
| Otherwise UTF-8 text | FR-8 | yes, `app/scan.py:126-130` |
| Fix Content-Length after changes | FR-9 | yes, `app/http1.py:240-252` |
| Forward chunked bodies correctly | FR-9 | yes, decoded and re-sent with Content-Length, `app/http1.py:198-223` |
| Config sets redact/block/log per type; block > redact > log | FR-10, FR-11 | yes, `app/config.py:162-167`, `app/policy.py:11-19` |
| redact replaces with `[REDACTED_EMAIL]` and forwards | FR-11 | yes, `app/scan.py:11,46-61` |
| block: 403 with types, never values | FR-11 | yes, `app/server.py:243-247`, `app/http1.py:75-89` |
| Never log sensitive values; type, count, host, masked hint | FR-12 | yes, `app/logs.py`, `app/scan.py:22-26` |
| Fail open on inspection crash, log the error | FR-13 | yes, `app/server.py:232-237` |
| Close failed upstream handshakes cleanly | FR-14 | yes, `app/server.py:267-271,282-284`, `_on_client` finally |
| Clean shutdown on Ctrl+C | FR-15 | yes, `app/server.py:99-115`, `app/main.py:19-26,45-46` |
| pytest unit tests for the detectors plus an integration test via the mock | FR-17 | yes, `tests/test_detectors.py`, `tests/test_integration.py` |
| Claude Code demo with HTTPS_PROXY and NODE_EXTRA_CA_CERTS, TLS verification on | FR-18 | scripts yes (`scripts/claude-via-proxy.ps1`, `.sh`). The run itself is the user's job; README pending |
| "If you leave something out, tell us how you'd build it" | plan.md Skipped, design.md Scaling | pending: README at the report stage |
| Answer 1: YAML config | FR-10, clar. 4 | yes, `app/config.py:207-223` (`safe_load`) |
| Answer 2: reject impossible SSNs, plus an SSN doc with an official link | FR-6, FR-19 | yes, `app/detectors.py:25-27`, `docs/ssn.md` (SSA link) |
| Answer 3: never forward unscanned; 413 over a configurable 10 MB limit | FR-16 | yes, `app/http1.py:174-175,207-208,233-234`, `app/config.py:180` |
| Answer 4: scan everything (JSON keys too) | FR-8, clar. 8 | yes, `app/scan.py:66-69` |
| Answer 5: request bodies only | clar. 7 | yes, only `body.data` is scanned |
| Answer 6: proxy won't start unless every type is listed; missing file is an error | FR-10 | yes, `app/config.py:162-167,207-213`, `app/main.py:57-67` (exit 2) |
| Answer 7: type list in an Anthropic-style error envelope | FR-11 | yes, `app/http1.py:75-89` |
| Answer 8: scan the decoded string | clar. 11 | yes for declared JSON, `app/scan.py:95` (header-trust caveat in item 4) |
| N4/N5: no latency or performance tests | NFR-1, NFR-2 | yes, only the FR-7 responsiveness check |
| feedback-1: NaN/Infinity, parse and scan | not recorded (Change log "(none)") | yes, `app/scan.py:93-95`; NaN plus redaction gives 400 (`:100-106`) |

## Builder claims

| Claim in a build file | True? (path:line) |
|---|---|
| Only JSONDecodeError/UnicodeDecodeError fall back to text; other ValueError and RecursionError give 400 | true, `app/scan.py:118-125`. BadRequest raised inside `_inspect_json` is also a non-ValueError ProxyError and propagates |
| BOM: JSON decoded with `utf-8-sig`; non-UTF-8 charset gives 400 | true, `app/scan.py:84-89,95,115-117`. The claim calls it a "user decision 'Yes, include it'", but no answers/feedback file in the job folder records it, so I can't verify it. Record it (feedback-2 or the Change log) |
| FM-1 fail open forwards the original decoded body and logs only the class name | true, `app/server.py:232-237`, `app/logs.py:243-249` |
| ProxyError from the scan is re-raised before fail-open (400 never forwards) | true, `app/server.py:232-233` |
| FM-2 413 before reading and before 100 Continue | true, `app/http1.py:174-177` |
| FM-3 sum checked at each chunk header | true, `app/http1.py:207-208` |
| FM-4 `decompressobj` with `max_length = limit + 1` | true, `app/http1.py:228-234` |
| FM-6 upstream TLS always verified; only default or injected context | true, `app/server.py:55-58`; no `CERT_NONE` anywhere in `app/`. The injected context isn't asserted to verify (nit) |
| FM-7 client TLS failure logs and closes | true, `app/server.py:306-308`, writer closed in `_on_client` finally (`:127-130`) |
| FM-13 check and insert with no await | true, `app/mitm.py:96-100` |
| FM-14 close listener, cancel idle, wait grace, cancel rest | true, `app/server.py:99-115` |
| FM-15 Content-Length built from the final bytes | true, `app/http1.py:242,250-251` (the original CL is always dropped) |
| Blocked sends nothing upstream | true, `app/server.py:243-247` returns before `open_connection` at `:254` (the claim cites `:241`, off by two) |
| Unchanged body is byte-identical | true, `app/scan.py:98-99,128-129` |
| `ESCAPED_EMAIL` built with `bytes([92])` | true, `tests/builder/test_internal_failures.py:28` |

## Critical logic to audit

1. `app/scan.py:79-81,114-125` - JSON or text is chosen by the declared `Content-Type`, and only `JSONDecodeError`/`UnicodeDecodeError` fall back to text. The candidate should explain why the fallback is narrow (rounds 2-6: every widening let `@`-escaped values through) and the trust assumption. Flaw (design-level, non-blocking): a JSON body labelled `text/plain`, or with a second `Content-Type` header (`application/json, text/plain` is joined by `Message.get` and is no longer a JSON media type), is text-scanned, so `jane@example.com` passes even under `email: block` (reproduced). The cheap hardening is to try `json.loads` whenever the body starts with `{` or `[`, whatever the header says, or to reject repeated Content-Type with 400.
2. `app/server.py:220-237` - The scan runs inline or in a thread, then the decision; any non-ProxyError exception fails open with the original decoded body. The candidate should show that the order of `except ProxyError: raise` before `except Exception` is what stops a 400 from becoming a fail-open forward. Looks right.
3. `app/http1.py:161-190,198-237` - Framing and limit enforcement. The CL+TE/multi-CL/non-chunked TE checks come first; the declared length is checked before 100 Continue; chunk sums are checked per header; inflate is bounded. The candidate should be able to explain why the raw chunked total is also capped at `limit` for compressed bodies. Looks right. Small point: `Content-Encoding` values are joined, so `gzip, gzip` gets 415 (fails closed, fine).
4. `app/http1.py:240-252` - Upstream head: drops hop-by-hop headers plus the ones `Connection` names plus the old Content-Length, and sets one CL from the final bytes. Flaw (nit): `Connection: host` removes Host and none is re-added, because the re-add at `:246` checks the original request, not the filtered list (reproduced: `POST / HTTP/1.1\r\nContent-Length: 1`). Fix: check for Host after filtering, or never drop `host`.
5. `app/mitm.py:93-100` and `app/server.py:99-115` - The cert cache get-or-create has no await (NFR-5), and graceful stop goes from cancelling idle tasks to the grace wait to cancelling the rest. The candidate should explain why the idle set is safe: it is added and discarded around the head read on the same task, and `_on_client` closes the writer on cancel. Looks right.

## Nits

- Record in requirements.md's Change log and design.md (A7, Body handling) these decisions: round 3 (re-encode failure gives 400), feedback-1 ("Parse and scan" NaN/Infinity) and the round 7 BOM/charset rule. Add the source of the BOM/charset decision.
- 4xx paths log `protocol_error`, not the `request` line NFR-8 describes (no action, counts or duration).
- gzip/deflate inflation (up to 10 MiB) runs on the event loop; `asyncio.to_thread` would match FR-7's spirit.
- An injected `upstream_ssl` is not checked for `CERT_REQUIRED`/`check_hostname` (design.md says it must verify); one assert in `__init__` would enforce it.
- HTTP/1.0 clients can receive a chunked response. A negative upstream `Content-Length` is not rejected (`app/http1.py:293-297`).
- There is no builder test for the CA key file mode (`app/mitm.py:60`).
- plan.md Skipped items marked "proposed: ask the interviewer" (Docker, metrics/health, production DLP features, other encodings) need the interviewer's confirmation, and the README should say how each would be built.
- `_forward` takes 9 parameters, and `scan.py` depends on `http1.BadRequest`. A tiny `errors` module or a request-context dataclass would read better.
