VERDICT: CHANGES

Round 1 review of the `proxy` service (backend, storage none, deploy local).

## Checklist

1. **Contract**: matches design.md (CLI exit codes, YAML keys, Python interfaces, error envelope and status table in `app/http1.py:46-89`, log line shapes in `app/logs.py`). One exception: the CONNECT 200 adds `Content-Length: 0` (`app/server.py:19-20`). design.md says `HTTP/1.1 200 Connection Established` and nothing else, and RFC 9110 §8.6 says a server MUST NOT send Content-Length in a 2xx response to CONNECT. See the DISPUTE under item 8.
2. **Hot path**: I traced it myself. Per request: one bounded head read, one body read into memory (max 10 MiB decoded), one scan (inline below 64 KiB, `asyncio.to_thread` at 64 KiB and above, `app/server.py:220-225`), one new upstream TCP connection (plus TLS on the MITM path), a streamed response relay, and one log line. There is no file I/O per request, apart from one temp-dir write per new MITM host when its leaf cert is created (`app/mitm.py:135-139`). This matches A4, A5 and A9. No latency SLA was agreed (NFR-1/2), and the FR-7 responsiveness test passes. Minor: gzip/deflate decompression (`app/http1.py:226-237`) runs on the event loop, at most about 10 MiB of output. That is a nit, not an SLA miss.
3. **Invariants under concurrency**: the only shared mutable state is the leaf-context cache. `server_context` checks and inserts with no await in between (`app/mitm.py:93-100`), and the `_conns`/`_idle` sets are only changed on the loop thread. There is no storage. This holds.
4. **Trust boundaries**: the request line, header names and values, obs-fold, CL/TE smuggling, chunk sizes, encoding whitelist, head size (reader limit 64 KiB) and CONNECT `host:port` are all validated on the server (`app/http1.py:110-190`, `app/server.py:23-48`). Userinfo in absolute-form targets is rejected. Error bodies are built from constants plus sorted type names. Logs carry class names only. Upstream TLS is always verifying (`app/server.py:55`). YAML is loaded with `safe_load`, and the pydantic models use `extra="forbid"`. Nothing is rendered as HTML.
5. **Protocol semantics**: hop-by-hop headers are stripped, including the ones named in `Connection`. Keep-alive works. `100 Continue` is sent only after the limit and encoding checks. Interim 1xx responses are relayed. No body is relayed for HEAD/1xx/204/304. Close-delimited responses are handled. The one problem is `Content-Length: 0` on the CONNECT 2xx (item 1). Nit: design.md Constraints says "ALPN `http/1.1` on both MITM sides", but the upstream context offers no ALPN (`app/server.py:55`). This is harmless, because without ALPN the server falls back to HTTP/1.1.
6. **UI states**: n/a (backend).
7. **No test gaming**: I found no hard-coded outputs or branches on test inputs. Two things exist only for tests: the `Content-Length: 0` on CONNECT (forced by the locked helper, see item 8) and the gate shim (approved as A2). The builder tests cover the CA mismatch, the A7 re-encode fallback and deep-nesting JSON. Missing: no test drives `main()`'s Ctrl+C path (`app/main.py:21-26,45-46`: cancel, `stop()`, exit 0), and the brief names that path. FM-14 tests `stop()` but not the CLI wrapper.
8. **Failure modes covered**: FM-1..FM-18 each have a `test_risk_*` (FM-12 lives in test_detectors.py). Each uses its FM's Trigger and would fail without its protection. I checked FM-1 (monkeypatched raise), FM-2 (no 100 before 413), FM-4 (bounded `max_length`), FM-6 (system trust store), FM-13 (same serial), FM-14 (grace, then cancel) and FM-17 (first event under 1 s).
DISPUTE: test_api_mitm_leaf_certificate_is_issued_by_proxy_ca - `tests/helpers.py:307-333` `parse_response` treats a 200 with no Content-Length and no chunking as close-delimited, so `RawConn.response()` never returns for a correct CONNECT 200. That forces `Content-Length: 0` into `_ESTABLISHED` (`app/server.py:19-20`). design.md does not ask for it, and RFC 9110 §8.6 forbids it ("MUST NOT send any Content-Length header field in any 2xx response to a CONNECT request"). Fix the helper: a 2xx answer to CONNECT ends at the blank line (pass the request method, or add a `connect=True` flag). The builder can then drop the header.
DISPUTE: test_risk_fm13_concurrent_first_use_of_leaf_cert - same cause (`conn.response()` after a raw CONNECT at `tests/test_risks.py:311-312`).
9. **Simplicity (karpathy)**: about 1,100 lines in `app/`. The modules are the nine from design.md, with no speculative options and no extra dependencies. The builder stayed in its own files (app/, scripts/, config.yaml, docs/ssn.md, tests/builder/, pyproject/uv.lock). The `CLAUDE.md` edit (`@AGENTS.md`) is factory-owned, not the builder's. The only code that does not trace to design.md is the CONNECT Content-Length.
10. **Readability for an interview**: the names are clear. The invariant comments are short and sit at the right places (fail-open, block before connect, cache with no await, `max_length`). No dead code. `_forward` takes 9 parameters, which is a nit. No test was over the time budget (the suite runs in 12.9 s).

## Independent check

| What the brief or an answer asks | In requirements.md? | Met by the code? (path:line) |
|---|---|---|
| Listen on a configurable port, default 127.0.0.1:3636 | FR-1 | yes, `app/config.py:36-37`, `app/server.py:72-77` |
| Forward plain HTTP requests | FR-2 | yes, `app/server.py:185-192`, `app/server.py:244-276` |
| HTTPS CONNECT: TLS MITM for configured AI hosts, other hosts tunneled untouched | FR-3, A10 | yes, `app/server.py:293-327` (MITM), `app/server.py:306-327` (raw pipe) |
| Handle concurrent clients | FR-1, NFR-3 | yes, one task per connection, `app/server.py:116-127`. Scenario 12 passes |
| One detector function per type returning type, offsets, value | FR-5, FR-6 | yes, `app/detectors.py:27-47` |
| Email: practical pattern, trade-offs explained | FR-5 | pattern at `app/detectors.py:17-20`, trade-offs in the docstring `app/detectors.py:3-8`. README is still the template (the explainer writes it at the report stage, per workplan) |
| SSN AAA-GG-SSSS | FR-6 | yes, `app/detectors.py:22-24` |
| Fast on multi-MB bodies without blocking the event loop | FR-7 | yes, linear patterns plus `asyncio.to_thread` at ≥ 64 KiB, `app/server.py:220-225` |
| JSON: scan string values, keep valid JSON | FR-8 | yes, `app/scan.py:62-70`, `app/scan.py:82-89` |
| Non-JSON as UTF-8 text | FR-8 | yes, surrogateescape, `app/scan.py:100-104` |
| Fix Content-Length after changes | FR-9 | yes, `app/http1.py:240-252` |
| Forward chunked bodies correctly | FR-9 | yes, decoded and re-sent with a Content-Length, `app/http1.py:198-223` |
| Config file sets redact/block/log per type; block > redact > log | FR-10 | yes, `app/config.py:22-27`, `app/policy.py:11-19` |
| Block: 403 with the types found, never the values | FR-11 | yes, `app/server.py:238-242`, `app/http1.py:75-89` |
| Redact replaces with `[REDACTED_EMAIL]` | FR-11 | yes, `app/scan.py:10`, `app/scan.py:45-60` |
| Never log values; only type, count, host, masked hint | FR-12 | yes, `app/logs.py`, `app/scan.py:21-25` |
| Fail open on inspection crash, log the error | FR-13 | yes, `app/server.py:217-232` |
| Close failed upstream handshakes cleanly | FR-14 | yes, `app/server.py:262-266` (502 then close), `app/server.py:301-303` |
| Shut down cleanly on Ctrl+C | FR-15 | `app/main.py:19-26,45-46`, `app/server.py:96-112`. `stop()` is tested; the CLI Ctrl+C path is not (finding 7) |
| pytest unit tests for detectors plus an integration test through the proxy to a mock | FR-17 | yes, `tests/test_detectors.py`, `tests/test_integration.py` |
| Claude Code demo with HTTPS_PROXY and NODE_EXTRA_CA_CERTS, SSL verification on | FR-18 | yes, `scripts/claude-via-proxy.ps1`, `scripts/claude-via-proxy.sh`. The user runs it |
| "If you leave something out, tell us how you'd build it" | plan.md Skipped, design Scaling | pending: README at the report stage |
| A1: YAML | Clarif. 4 | yes, `app/config.py:74-77` (`safe_load`) |
| A2: reject impossible SSNs, plus a doc with an official link | FR-6, FR-19 | yes, `app/detectors.py:21-24`, `docs/ssn.md` (SSA randomization link) |
| A3: body over the limit gets 413, default 10 MB, configurable | FR-16 | yes, `app/config.py:40`, `app/http1.py:174-175,207-208,233-234` |
| A4: "scan everything" (read as: JSON keys too) | FR-8, Assumptions | yes, keys at `app/scan.py:67-69`. The order swap with A5 is stated in requirements Assumptions, and plan approval accepted it |
| A5: request bodies only | Clarif. 7 | yes, only `body.data` is scanned, `app/server.py:217-232` |
| A6: every type listed; a missing file is a startup error | FR-10 | yes, `app/config.py:22-27,67-71`, `app/main.py:42-44` (exit 2) |
| A7: type list in an Anthropic-style error envelope | FR-11 | yes, `app/http1.py:75-89` |
| A8: scan the decoded string | FR-8 | yes, `app/scan.py:83` (`json.loads`, then scan) |
| N4/N5: no latency or perf tests | NFR-1, NFR-2 | yes, only the FR-7 responsiveness check exists |

## Builder claims

| Claim in a build file | True? (path:line) |
|---|---|
| FM-1 fail open: any scan/decide exception, class name logged, original body forwarded | true, `app/server.py:217-232`, `app/logs.py:47-49` |
| FM-2 declared length over the limit rejected before reading and before 100 Continue | true, `app/http1.py:174-177` |
| FM-3 chunk sum checked at each chunk header | true, `app/http1.py:207-208` |
| FM-4 `decompressobj` with `max_length = limit + 1` | true, `app/http1.py:228-234` |
| FM-5/FM-6 502 then close; only verifying upstream contexts | true, `app/server.py:55`, `app/server.py:262-266` |
| FM-7 `client_tls_error` and close | true, `app/server.py:297-303` |
| FM-10 smuggling checks | true, `app/http1.py:161-167` |
| FM-11 431 through the reader limit | true, `app/server.py:76`, `app/http1.py:128-129` |
| FM-13 cache check and insert with no await | true, `app/mitm.py:93-100` |
| FM-14 graceful stop: close listener, cancel idle, wait grace, cancel | true, `app/server.py:96-112` |
| FM-15 Content-Length built from the final bytes | true, `app/http1.py:250-251` |
| Block sends nothing upstream (403 before any connect) | true, `app/server.py:238-242` comes before `open_connection` at `:249` |
| Unchanged body is the same bytes object | true, `app/scan.py:86-87,101-102` |
| "RFC 9110 says a server **should not** send [Content-Length on a CONNECT 2xx] ... a small, documented deviation" | false. RFC 9110 §8.6 says MUST NOT. The header is in the code only because the locked helper needs it (`app/server.py:19-20`); see the DISPUTE |
| Userinfo in absolute-form target gets 400 | true, `app/server.py:187` |
| Deep-nesting JSON scanned as text, not failed open | true, `app/scan.py:96-99`, `tests/builder/test_internal_failures.py:29-33` |

## Critical logic to audit

1. `app/server.py:217-232` - Fail-open and offload: the scan runs inline or in `to_thread`, then `decide()`. Any exception forwards `body.data` with action `allow` and logs only the class name. - The candidate should be able to explain that fail-open forwards a body that might have been blocked: the brief requires it, and size and encoding problems still fail closed earlier in `read_body`. They should also know that `decide()` is inside the try. - Looks right.
2. `app/http1.py:161-190` - Body framing and limit: CL/TE smuggling gets 400, an unknown encoding gets 415, a declared CL over the limit gets 413 before `100 Continue`, chunked sizes are summed per header, and gzip output is bounded at limit + 1. - Check that the gzip path counts the limit on the raw (compressed) size as well as the decoded size. - Small flaw: when `Content-Encoding: gzip` comes with an empty body, `Body(..., decoded=False)` is returned (`:188-189`), so the `Content-Encoding` header is forwarded with an empty body. This is harmless.
3. `app/server.py:238-276` with `app/http1.py:240-252` - The block decision comes before any upstream socket exists. The upstream head is rebuilt from the final bytes: hop-by-hop headers and the headers named in `Connection` are dropped, `Content-Encoding` is dropped when it was decoded, and exactly one Content-Length is written. - Check the bodyless GET/HEAD rule at `:250`. - Looks right. Note that the original `Host` is kept for absolute-form targets, as design.md says, rather than being rewritten from the URI.
4. `app/scan.py:35-60` - One pass runs every detector. Counts and hints cover all types, but only `redact_types` are replaced. Overlaps resolve by earliest start, then longest. Keys go through `text()` in `walk`. - Check the mixed policy case (email log, ssn redact) and `123-45-6789@example.com`. - Looks right.
5. `app/server.py:19-20` and `app/server.py:96-112` - The CONNECT reply and graceful stop. - Flaw: `Content-Length: 0` on the 2xx CONNECT breaks RFC 9110 §8.6. It exists only for the test helper (DISPUTE). `stop()` does not await `Server.wait_closed()`, which is fine on 3.12+ because tasks are tracked in `_conns`.

## Required changes

1. Test writer: fix `tests/helpers.py` `parse_response`/`RawConn.response` so that a 2xx answer to CONNECT is head-only (a body-less response). Then re-lock. This resolves the two DISPUTEs above.
2. Builder: after the re-lock, remove `Content-Length: 0` and its comment from `_ESTABLISHED` (`app/server.py:19-20`), so the reply is exactly `HTTP/1.1 200 Connection Established\r\n\r\n` as design.md says. Correct the claim in build-proxy.md.
3. Builder: add a test in `tests/builder/` for the CLI Ctrl+C path. For example, run `main()`'s `_run` with a task that is cancelled, and assert that `stop()` ran and `active_connections == 0`. Or check that `main` returns 0 when `asyncio.run` raises `KeyboardInterrupt` (patch `app.main.asyncio.run`).

## Nits

- Upstream context does not offer ALPN `http/1.1` (design.md Constraints says "both MITM sides"). This is harmless. If you change it, set ALPN on the default context only, not on an injected one.
- gzip/deflate decompression of up to 10 MiB runs on the event loop (`app/http1.py:226-237`). It could share the `to_thread` offload.
- `_forward` takes 9 positional parameters. A small request-context dataclass would read better in an interview.
- README.md is still the factory template. The explainer must add the email trade-offs, the key-collision rule (FR-8), the demo steps and "what we'd build next".
