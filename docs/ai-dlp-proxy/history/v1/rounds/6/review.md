VERDICT: CHANGES

Round 6 review of the `proxy` service (backend, storage none, deploy local, layout new). Both
round 5 blockers are fixed. Repeated JSON keys are now all scanned (`app/scan.py:69-72`, `:75`,
`:86`), and `ESCAPED_EMAIL` really holds a backslash escape
(`tests/builder/test_internal_failures.py:27`). One blocking finding is left. It is the same
"valid JSON falls back to the raw-text scan" class as rounds 2-5, and it takes a one-line fix.

1. **Valid JSON with a long integer skips JSON decoding, so `\u`-escaped values get through,
   even under `block`.** `app/scan.py:112-113` catches every `ValueError` from `_inspect_json`
   as "not JSON after all (nothing was decoded)". But `json.loads` also raises a plain
   `ValueError` (not `JSONDecodeError`) for an integer of more than 4300 digits (CPython's
   int-conversion limit). RFC 8259 allows such a number, and lenient parsers accept it (Node's
   `JSON.parse` turns it into a float). The body then gets the text scan, which does not decode
   `@`. I reproduced it:
   `{"n":<5000 digits of 1>,"m":"jane@example.com"}` as `application/json` gives
   `counts={}` and the input bytes unchanged, both with `redact_types={"email"}` and with an
   empty set, so `email: block` forwards it too. This breaks clarification 11 ("scan the decoded
   string") and answer 3 ("we should not forward anything unscanned").
   **Fix:** in `inspect_body`, narrow the fallback to `except (json.JSONDecodeError,
   UnicodeDecodeError):` (only these mean "not JSON / not UTF-8"). Any other `ValueError` from
   parsing becomes `BadRequest`, the same fail-closed rule as `RecursionError` at
   `app/scan.py:108-111`. Locked scenario 31 (`not json a@b.io`) still passes, because that is a
   `JSONDecodeError`. Add a builder test: the body above under `email: block` gets 400 (or 403),
   and the mock receives nothing. Also fix the comment at `:113`.

## Checklist

1. **Contract**: The CLI, config keys, Python interfaces, error envelope, status table, log line shapes and CONNECT reply all match design.md (`app/main.py:29-47`, `app/config.py:34-83`, `app/http1.py:38-89`, `app/logs.py`, `app/server.py:20`). Known drift that does not block: design.md A7 and "Body handling" still say NaN/Infinity are rejected and that a failed re-encode falls back to text. The code follows the user's later decisions (round 3: 400; feedback-1.md: "Parse and scan"), but requirements.md's Change log still says "(none)". The spec writer should record both decisions.
2. **Hot path**: I derived it myself. Per request: one head read (at most 64 KiB) and one body read (at most 10 MiB decoded; gzip/deflate is inflated inline, bounded to limit + 1). The scan runs inline below 64 KiB and in `asyncio.to_thread` from 64 KiB up (`app/server.py:223-228`). Then `decide()`, one new upstream TCP connection (plus TLS on MITM), one write, a streamed relay and one log line. No file I/O except the temp-dir write the first time a MITM host is seen (`app/mitm.py:135-139`). No SLA was agreed (NFR-1/2). The FR-7 responsiveness test passes. Matches the claims.
3. **Invariants under concurrency**: Storage is none. The leaf cache does check and insert with no await in between (`app/mitm.py:96-100`). `_conns` and `_idle` change only on the loop thread. Block is decided before any upstream connect (`app/server.py:243-247`). Content-Length is built from the final bytes (`app/http1.py:240-252`). All hold. "Nothing unscanned is forwarded" is broken by finding 1, but that is a scan gap, not a race.
4. **Trust boundaries**: Framing and smuggling (`app/http1.py:161-167`), head size (`:128-129`), chunk syntax (`:203-205`), the encoding whitelist (`:171-173`), header bytes (`:115`), the CONNECT/absolute-form authority and userinfo (`app/server.py:23-48,190`) and the config (pydantic, `safe_load`) are all validated. Error bodies are built from constants, and logs carry exception class names only. **Finding 1 (blocking):** `app/scan.py:112` treats valid JSON as text. A UTF-8 BOM prefix has the same effect (see Nits; the user has not decided it yet).
5. **Protocol semantics**: Hop-by-hop headers and the headers named in `Connection` are stripped (`app/http1.py:242`). `100 Continue` is sent only after the limit and encoding checks (`:171-177`). Interim 1xx responses are relayed (`app/server.py:264-266`). HEAD/1xx/204/304 get no body (`app/http1.py:284`). A close-delimited response closes the client connection. The CONNECT 2xx has no Content-Length, and every error has `Connection: close` (A6). Correct.
6. **UI states**: n/a (backend).
7. **No test gaming**: No hard-coded outputs, no branches on test inputs, no test-only paths (the gate shim is approved as A2). The builder tests now use a real escape and would fail without their fixes. The new repeated-key test fails on the round 5 code (the first value was dropped). Missing: a builder test for finding 1. Nothing else is left out beyond plan.md's `## Skipped`. Docker, metrics, other encodings and production DLP features are listed there but still marked "proposed: ask the interviewer" (see Nits).
8. **Failure modes covered**: FM-1..FM-18 each have a `test_risk_*` (FM-12 at `tests/test_detectors.py:111`). I read the tests against the code: FM-1 checks the original bytes and that the class name, not the message, is logged; FM-13 compares serials; FM-14 checks refusal plus both timing cases; FM-18 uses real `\u` escapes. Each uses its Trigger and would fail without the protection. No DISPUTE.
9. **Simplicity (karpathy)**: About 1,100 lines in the nine planned modules. No speculative options, abstractions or extra dependencies. `_Pairs` is the minimum needed to keep repeated keys. The builder stayed in its files (`app/`, `scripts/`, `config.yaml`, `docs/ssn.md`, `tests/builder/`, `pyproject.toml`, `uv.lock`). The README is still the template, as the workplan expects (the explainer writes it).
10. **Readability for an interview**: Clear names, with short comments at each invariant. No dead code. The comment at `app/scan.py:113` ("nothing was decoded") is wrong for finding 1, and an interviewer would probe exactly that. Nothing is over the test-time budget (164 passed in 19.38 s).

## Independent check
| What the brief or an answer asks | In requirements.md? | Met by the code? (path:line) |
|---|---|---|
| Listen on a configurable port, default 127.0.0.1:3636 | FR-1 | yes, `app/config.py:36-37`, `app/server.py:73-81` |
| Forward plain HTTP | FR-2 | yes, `app/server.py:188-200,249-281` |
| CONNECT: MITM for configured AI hosts, tunnel others untouched | FR-3 | yes, `app/server.py:298-309` (MITM), `:311-332` (raw pipe) |
| Handle concurrent clients | FR-1, NFR-3 | yes, one task per connection, `app/server.py:119-130` |
| One detector function per type returning type, offsets, value | FR-5, FR-6 | yes, `app/detectors.py:27-47` |
| Email: practical pattern, explain trade-offs | FR-5 | pattern yes (`app/detectors.py:17-20`); trade-offs in the docstring (`:1-8`); README comes at the report stage |
| SSN AAA-GG-SSSS; reject impossible numbers (answer 2) | FR-6 | yes, `app/detectors.py:21-24` |
| SSN document with an official link (answer 2) | FR-19 | yes, `docs/ssn.md` (SSA randomization link, "what it cannot know") |
| Fast on multi-MB bodies without blocking the loop | FR-7 | yes, `asyncio.to_thread` from 64 KiB up, `app/server.py:223-228`; linear patterns |
| JSON: scan string values, keep valid JSON | FR-8 | yes for parsed JSON, `app/scan.py:84-98`; repeated keys now all scanned, `:69-72`. **Not for JSON with a >4300-digit integer (finding 1)** |
| Scan everything, incl. keys (answer 4) | FR-8, Clarification 8 | yes, `app/scan.py:72` |
| Scan the decoded string (answer 8) | FR-8, Clarification 11 | yes, `app/scan.py:86`, except finding 1 and BOM-prefixed JSON |
| NaN/Infinity: parse and scan (feedback-1) | not recorded (Change log "(none)") | yes, `app/scan.py:85-86`; NaN plus redaction gives 400 (`:91-97`) |
| Otherwise UTF-8 text | FR-8 | yes, `app/scan.py:114-118` (surrogateescape) |
| Fix Content-Length after changes | FR-9 | yes, `app/http1.py:240-252` |
| Forward chunked bodies correctly | FR-9 | yes, decoded then re-sent with Content-Length, `app/http1.py:198-223` |
| Config file sets redact/block/log per type; YAML (answer 1) | FR-10 | yes, `app/config.py:22-27,67-83` |
| Block beats redact beats log | FR-10 | yes, `app/policy.py:11-19` |
| 403 with types, never values, Anthropic-style envelope (answer 7) | FR-11 | yes, `app/http1.py:75-89`, `app/server.py:243-247` |
| Proxy never starts without a complete policy; missing file is an error (answer 6) | FR-10 | yes, `app/config.py:67-83`, `app/main.py:34-47` |
| Over-limit body gets 413, never forwarded unscanned, configurable 10 MB (answer 3) | FR-16 | yes, `app/http1.py:174-175,207-208,226-237`; `max_body_bytes` |
| Request bodies only (answer 5) | FR-2/3, Assumptions | yes, only `body.data` is scanned, `app/server.py:216-237` |
| Logs: type, count, host, masked hint only | FR-12 | yes, `app/logs.py:15-65`, `app/scan.py:22-26,40-44` |
| Fail open on inspection crash, log the error | FR-13 | yes, `app/server.py:234-237` (class name only) |
| Close failed upstream handshakes cleanly | FR-14 | yes, 502 plus close, `app/server.py:267-271,314-317`; FM-5/FM-6 pass |
| Clean shutdown on Ctrl+C | FR-15 | yes, `app/server.py:99-115`, `app/main.py:19-26,45` |
| pytest detector unit tests plus an integration test through the proxy | FR-17 | yes, `tests/test_detectors.py`, `tests/test_integration.py` |
| Claude Code demo with HTTPS_PROXY and NODE_EXTRA_CA_CERTS, SSL verification on | FR-18 | yes, `scripts/claude-via-proxy.ps1`, `scripts/claude-via-proxy.sh`; the user has to run it |
| Latency out of scope (N4); no performance tests (N5) | NFR-1, NFR-2 | yes, only the FR-7 responsiveness check |
| "If you leave something out, tell us how you'd build it" | plan.md Skipped, design.md Scaling | pending: the README is written at the report stage |

## Builder claims
| Claim in a build file | True? (path:line) |
|---|---|
| Repeated JSON keys are all scanned; the later value wins | true, `app/scan.py:69-72,75,86`; I reproduced `{"m":"jane@example.com","m":"hi"}`, which gives `counts={'email': 1}` and redacts to `{"m":"hi"}` |
| `ESCAPED_EMAIL` really is escaped; the NaN test fails without the round 5 fix | true, `tests/builder/test_internal_failures.py:27` (built with `bytes([92])`); with `parse_constant` rejection the body would fall back to text and give `counts={}` |
| FM-18: escaped values are scanned on the decoded JSON, "never a raw-text fallback" | **false** for valid JSON that Python's `json.loads(str)` rejects: >4300-digit integers (finding 1) and a UTF-8 BOM (nit), `app/scan.py:112-113` |
| Round 3: only "not JSON at all (`JSONDecodeError`, invalid UTF-8)" is scanned as text | **false**: the code catches every `ValueError`, which also covers the int-digit limit, `app/scan.py:112` |
| FM-1 fail open logs only the class name and forwards the original decoded body | true, `app/server.py:234-237`, `app/logs.py:47-49` |
| `ProxyError` from scan is re-raised before fail-open, so a 400 is never forwarded | true, `app/server.py:232-233` |
| FM-2/3/4: limit before `100 Continue`, per-chunk sum, bounded inflate | true, `app/http1.py:174-177,207-208,226-237` |
| FM-6: upstream TLS only through verifying contexts | true, `app/server.py:55-58,257`; no `CERT_NONE` anywhere in `app/` |
| FM-10 smuggling gets 400 | true, `app/http1.py:161-167` |
| FM-13 cert cache check and insert with no await | true, `app/mitm.py:93-100` |
| FM-14 graceful stop: close the listener, cancel idle connections, grace, then cancel | true, `app/server.py:99-115` |
| Blocked request sends nothing upstream | true, `app/server.py:243-249` (403 before `open_connection`) |
| FM-15 Content-Length from the final bytes | true, `app/http1.py:242,250-251` |

## Critical logic to audit
1. `app/scan.py:112-113` - the declared-JSON parse failure falls back to the raw-text scan - the candidate should be able to say which exceptions mean "not JSON" - **flaw (finding 1)**: a bare `except ValueError` also catches CPython's 4300-digit int limit, so valid JSON is scanned as text and `\u` escapes get past even `block`. A UTF-8 BOM (`JSONDecodeError("Unexpected UTF-8 BOM")`) has the same effect, although `json.loads(bytes)` accepts it.
2. `app/server.py:220-247` - the inspection pipeline: inline or worker-thread scan, `ProxyError` re-raised before fail-open, `decide()`, and the 403 before any upstream connect - check the order of the `except` clauses and that `data` is reset to the original decoded body on fail-open - looks right. Note that a crash in `decide()` also fails open, which A8 allows.
3. `app/http1.py:161-190,226-237` - framing checks, the limit check before `100 Continue`, the per-chunk sum and `decompressobj(max_length=limit+1)` - check the gzip-bomb bound and that a trailing-garbage stream gets 400 - looks right. Small: a gzip-labelled empty body returns `decoded=False` (`:188`), so `Content-Encoding: gzip` is forwarded with `Content-Length: 0`. That is harmless.
4. `app/scan.py:36-61` - redaction: counts and hints for every match, then redact matches sorted by (start, -length), skipping overlaps - check the overlap rule and that `changed` stays False when only log types matched (byte-identical forward) - looks right.
5. `app/mitm.py:93-100` - leaf `SSLContext` cache - explain why there is no lock: there is no await between `get` and the insert, and `_make_context` is synchronous - looks right. Cert generation (a few ms) blocks the loop once per host, as A9 accepts.

## Nits
- BOM-prefixed or `charset=utf-16` JSON still falls back to the text scan (round 5 nit; the build file says "no decision yet"). Decoding with `"utf-8-sig"` in `_inspect_json` would close the BOM case cheaply. Otherwise ask the user whether declared JSON that does not parse should get 400.
- 4xx paths (400/413/415/431) log `protocol_error` but no `request` line, while NFR-8 asks for one line per request. Mention it in the deep dive.
- `scan.py` imports `BadRequest` from `http1`, so the pure scan module depends on the HTTP layer. A local `ScanRejected` mapped to 400 in `server.py` would be cleaner, but this is optional.
- `_forward` takes nine parameters. A small dataclass for the target (host, port, tls, path, authority) would read better.
- requirements.md Change log and design.md A7 should record the round 3 (400) and feedback-1 ("Parse and scan") decisions.
- plan.md Skipped items still marked "proposed: ask the interviewer" (Docker, metrics, other encodings, production DLP features) need the interviewer's confirmation before the report.
