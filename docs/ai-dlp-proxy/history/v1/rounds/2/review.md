VERDICT: CHANGES

Round 2 review of the `proxy` service (backend, storage none, deploy local). All round 1 required
changes are done: the CONNECT 200 is exactly `HTTP/1.1 200 Connection Established\r\n\r\n`
(`app/server.py:19-20`), the locked helper takes `connect=True` (`tests/helpers.py:308-324`), the
Ctrl+C path has builder tests (`tests/builder/test_internal_ctrl_c.py`), and the default upstream
context offers ALPN http/1.1 (`app/server.py:55-57`). One new blocking finding, about the scan
fallback, is under item 4.

## Checklist

1. **Contract**: matches design.md. CLI exit codes 0 and 2 (`app/main.py:29-47`), YAML keys and bounds (`app/config.py:34-56`), Python interfaces, the error envelope and status table (`app/http1.py:38-89`), log line shapes (`app/logs.py`), and the CONNECT reply (`app/server.py:20`).
2. **Hot path**: I derived it myself. Each request does one bounded head read and one body read (up to 10 MiB decoded). The scan runs inline below 64 KiB and in `asyncio.to_thread` from 64 KiB up (`app/server.py:223-228`). Then one new upstream TCP connection (plus TLS on the MITM path), one write, a streamed relay and one log line. No file I/O per request, except one temp-dir write per new MITM host (`app/mitm.py:135-139`). No latency SLA was agreed (NFR-1/2), and the FR-7 responsiveness test passes. Nit (carried over): gzip/deflate decompression of up to 10 MiB runs on the event loop (`app/http1.py:226-237`).
3. **Invariants under concurrency**: there is no storage. The only shared mutable state is the leaf-context cache, which checks and inserts with no await in between (`app/mitm.py:91-95`), plus the `_conns`/`_idle` sets, which change only on the loop thread. This holds.
4. **Trust boundaries**: framing, smuggling, head size, the encoding whitelist, chunk sizes, CONNECT `host:port`, userinfo and config are all validated (`app/http1.py:110-190`, `app/server.py:23-48,188-193`). Error bodies use constants only, and logs carry class names only. **Finding (blocking):** the JSON re-encode fallback drops findings that were made on the decoded string. If a JSON body parses but `json.dumps(...).encode()` fails (`1e999` overflows to infinity, or a lone `\ud800` escape), `inspect_body` falls back to scanning the raw text (`app/scan.py:94-104`). The raw text does not decode `@`, so an escaped email is neither counted nor redacted. Reproduced: `{"n":1e999,"m":"jane@example.com","s":"123-45-6789"}` with both types on redact gives `{"n":1e999,"m":"jane@example.com","s":"[REDACTED_SSN]"}` and `counts={"ssn":1}`. With policy `email: block, ssn: redact`, the decision becomes `redact` and the email goes upstream, which defeats `block`. This breaks clarification 11 ("scan the decoded string"), FR-8 and the user's "never forward anything unscanned". design.md A7 prescribes this fallback, so the design and the code both need a fix (see Required changes).
5. **Protocol semantics**: hop-by-hop headers and the headers named in `Connection` are stripped. Keep-alive works. `100 Continue` is sent only after the limit and encoding checks. Interim 1xx responses are relayed. HEAD/1xx/204/304 get no body. Close-delimited responses close the client. The CONNECT 2xx carries no Content-Length (RFC 9110 §8.6). Correct.
6. **UI states**: n/a (backend).
7. **No test gaming**: I found no hard-coded outputs, no branches on test inputs and no test-only paths (the gate shim is approved as A2). Builder tests cover the CA mismatch, the A7 fallback, deep nesting and the CLI Ctrl+C path. Gap: no builder test covers an escaped value combined with a re-encode failure. The existing `test_internal_json_that_cannot_be_reencoded_is_redacted_as_text` uses an unescaped email, so it hides the item 4 bug.
8. **Failure modes covered**: FM-1..FM-18 each have a `test_risk_*` (FM-12 is in `tests/test_detectors.py:111`). Each uses its FM's Trigger and would fail without its protection. I re-read FM-13 and FM-14 against the fixed helper, and FM-18 (real `\u` escapes, `tests/test_risks.py:428`). No DISPUTE this round.
9. **Simplicity (karpathy)**: about 1,100 lines across the nine planned modules. No speculative options or extra dependencies. The builder stayed in its files (app/, scripts/, config.yaml, docs/ssn.md, tests/builder/, pyproject/uv.lock). The `CLAUDE.md` `@AGENTS.md` line and `AGENTS.md` come from the factory.
10. **Readability for an interview**: clear names, with short comments at each invariant (fail-open, block before connect, cache with no await, `max_length`). No dead code. Nit: `_forward` still takes 9 parameters. No test is over the time budget (pytest takes 14.7 s).

## Independent check

| What the brief or an answer asks | In requirements.md? | Met by the code? (path:line) |
|---|---|---|
| Listen on a configurable port, default 127.0.0.1:3636 | FR-1 | yes, `app/config.py:36-37`, `app/server.py:75-81` |
| Forward plain HTTP requests | FR-2 | yes, `app/server.py:187-195`, `app/server.py:247-279` |
| CONNECT: TLS MITM for configured AI hosts, other hosts tunneled untouched | FR-3, A10 | yes, `app/server.py:296-308` (MITM), `app/server.py:309-330` (raw pipe) |
| Handle concurrent clients | FR-1, NFR-3 | yes, one task per connection (`app/server.py:119-130`) |
| One detector function per type, returning type, offsets and value | FR-5, FR-6 | yes, `app/detectors.py:35-44` |
| Email: practical pattern, with the trade-offs explained | FR-5 | pattern at `app/detectors.py:17-20`, trade-offs at `:3-8`. The README is still the template (the explainer writes it at the report stage) |
| SSN AAA-GG-SSSS | FR-6 | yes, `app/detectors.py:22-24` |
| Fast on multi-MB bodies without blocking the event loop | FR-7 | yes, linear patterns plus `to_thread` (`app/server.py:223-228`) |
| JSON: scan string values and keep the body valid JSON | FR-8 | yes, `app/scan.py:62-70,82-89` |
| Non-JSON as UTF-8 text | FR-8 | yes, `app/scan.py:100-104` |
| Fix Content-Length after changes | FR-9 | yes, `app/http1.py:240-252` |
| Forward chunked bodies correctly | FR-9 | yes, `app/http1.py:198-223` (decoded, re-sent with a Content-Length) |
| Config sets redact/block/log per type; block > redact > log | FR-10 | yes, `app/config.py:22-27`, `app/policy.py:11-19` |
| Block: 403 with the types found, never the values | FR-11 | yes, `app/server.py:241-245`, `app/http1.py:75-89`. But it can be bypassed through the item 4 fallback |
| Redact with `[REDACTED_EMAIL]` | FR-11 | yes, `app/scan.py:10,54` |
| Never log values; only type, count, host and a masked hint | FR-12 | yes, `app/logs.py`, `app/scan.py:21-25` |
| Fail open on an inspection crash, and log it | FR-13 | yes, `app/server.py:232-235` |
| Close failed upstream handshakes cleanly | FR-14 | yes, `app/server.py:265-269`, `:304-306`, `:312-315` |
| Shut down cleanly on Ctrl+C | FR-15 | yes, `app/main.py:19-26,45-46`, `app/server.py:99-115`. Tested in `tests/builder/test_internal_ctrl_c.py` |
| pytest unit tests for the detectors, plus an integration test through the proxy | FR-17 | yes, `tests/test_detectors.py`, `tests/test_integration.py` |
| Claude Code demo with HTTPS_PROXY and NODE_EXTRA_CA_CERTS, SSL verification on | FR-18 | yes, `scripts/claude-via-proxy.ps1`, `scripts/claude-via-proxy.sh`. The user runs it |
| "If you leave something out, tell us how you'd build it" | plan Skipped, design Scaling | pending: README at the report stage |
| Answer 1: YAML | Clarif. 4 | yes, `app/config.py:74-77` (`safe_load`) |
| Answer 2: reject impossible SSNs, plus a doc with an official link | FR-6, FR-19 | yes, `app/detectors.py:22-24`, `docs/ssn.md` (SSA link) |
| Answer 3: never forward unscanned; 413 over a configurable 10 MB limit | FR-16 | the size part, yes (`app/http1.py:174-175,207-208,233-234`). The "never unscanned" part is broken for JSON that cannot be re-encoded (item 4) |
| Answer 4: scan everything (read as: JSON keys too) | FR-8, Assumptions | yes, `app/scan.py:67-69`. The swap with answer 5 is recorded and was approved at plan time |
| Answer 5: request bodies only | Clarif. 7 | yes, only the body is scanned (`app/server.py:220-235`) |
| Answer 6: every type listed; a missing file is a startup error | FR-10 | yes, `app/config.py:22-27,67-71`, `app/main.py:42-44` |
| Answer 7: Anthropic-style error envelope | FR-11 | yes, `app/http1.py:75-89` |
| Answer 8: scan the decoded string | FR-8 | yes when re-encoding succeeds (`app/scan.py:83`). **No** in the re-encode fallback (`app/scan.py:94-104`), see item 4 |
| N4/N5: no latency or perf tests | NFR-1/2 | yes, only the FR-7 responsiveness check exists |

## Builder claims

| Claim in a build file | True? (path:line) |
|---|---|
| CONNECT 200 is exactly the status line, with no Content-Length | true, `app/server.py:19-20` |
| Ctrl+C: cancelling `_run` runs `stop()`, and `main` returns 0 | true, `app/main.py:24-26,45-46`. The tests are `tests/builder/test_internal_ctrl_c.py:16-55` |
| Default upstream context offers ALPN http/1.1; an injected one is left alone | true, `app/server.py:55-58` |
| FM-1 fail open with the class name only | true, `app/server.py:232-235`, `app/logs.py:47-49` |
| FM-2 413 before the body and before 100 Continue | true, `app/http1.py:174-177` |
| FM-3 chunk sum checked at each chunk header | true, `app/http1.py:207-208` |
| FM-4 `max_length = limit + 1` | true, `app/http1.py:230` |
| FM-5/FM-6 502 then close; verifying contexts only | true, `app/server.py:55-58,265-269` |
| FM-10 smuggling checks | true, `app/http1.py:163-167` |
| FM-13 cache check and insert with no await | true, `app/mitm.py:91-95` |
| FM-14 close listener, cancel idle connections, wait for the grace period, cancel | true, `app/server.py:99-115` |
| FM-18 "escaped values: `app/scan.py:83` (scans the decoded JSON strings)" | partly false. True only while the redacted object can be re-encoded. On a re-encode failure the decoded findings are discarded (`app/scan.py:94-104`); reproduced above |
| "JSON that cannot be parsed because of deep nesting is scanned as text, not failed open" | true (`app/scan.py:96`). It has the same blind spot for `\u` escapes, so a deeply nested body with an escaped email is forwarded unredacted |
| Block sends nothing upstream | true, `app/server.py:241-245` comes before `open_connection` at `:252` |

## Critical logic to audit

1. `app/scan.py:82-104` - JSON scan and the A7 text fallback. - Ask what happens to findings in the decoded JSON when `json.dumps(...).encode("utf-8")` raises. - **Flaw:** the fallback rescans the raw bytes and discards the JSON-level counts. An escaped email or SSN (`@`, `-`) next to `1e999` or a lone `\ud800` is neither redacted nor counted, so it can even get past `block`. Deep nesting (RecursionError) has the same gap.
2. `app/server.py:220-245` - Fail-open, offload, then decide before any upstream connect. - Explain that fail-open forwards a body that could have been blocked (the brief asks for this), while size and encoding problems fail closed earlier in `read_body`. `decide()` is inside the try. - Looks right.
3. `app/http1.py:161-190` - Framing and the limit: CL/TE smuggling gives 400, an unknown encoding 415, a declared CL over the limit 413 before `100 Continue`, chunk sums are checked per chunk header, and gzip output is bounded at limit + 1. - Small flaw (carried over): `Content-Encoding: gzip` with an empty body returns `decoded=False` (`:188-189`), so the header is forwarded on an empty body. This is harmless.
4. `app/http1.py:240-252` - The upstream head is built from the final bytes: hop-by-hop headers and the ones named in `Connection` are dropped, `Content-Encoding` is dropped when the body was decoded, and exactly one Content-Length is written. - Check the bodyless GET/HEAD rule at `:250`. - Looks right. Note that the client's `Host` is kept, while the connect target comes from the URI or the CONNECT authority, so a spoofed Host cannot redirect where the proxy connects.
5. `app/server.py:296-308` with `app/config.py:45-56` - A host counts as an AI host only on an exact name match (A10). - Be ready to say that `CONNECT <AI host IP>:443` or an unlisted alias is tunneled uninspected. That follows from the design and belongs in the README's limits. - Looks right per design.

## Required changes

1. Fail closed when a parsed JSON body cannot be re-encoded, instead of falling back to the raw-text scan. Two simple ways:
   - (a) in `_inspect_json`, catch the `json.dumps`/`encode` failure and raise a dedicated exception that the server maps to `400 invalid_request`. It must be caught in `app/server.py` before the generic fail-open `except Exception`.
   - (b) keep the JSON scan's counts and hints in the fallback so `decide()` still sees every type, and turn a pending redaction that cannot be applied into a 400.

   Apply the same rule to the `RecursionError` case: a body declared as JSON that cannot be decoded as JSON for depth reasons. Keep scenario 31 (`not json a@b.io` scanned as text) as it is, since nothing was ever decoded there. Update design.md A7 to match (one line).
2. Replace or extend `tests/builder/test_internal_json_that_cannot_be_reencoded_is_redacted_as_text` with an escaped email (`jane@example.com`) plus `1e999`, and with a lone `\ud800`. Assert that the escaped value is never forwarded and that `email: block` still blocks.

## Nits

- gzip/deflate decompression runs on the event loop (`app/http1.py:226-237`). It could share the `to_thread` offload.
- `_forward` takes 9 parameters. A small request-context dataclass would read better.
- README.md is still the factory template. The explainer must add the email trade-offs, the key-collision rule (FR-8), the exact-match AI-host limit (an IP or alias is tunneled), the demo steps and "what we'd build next".
