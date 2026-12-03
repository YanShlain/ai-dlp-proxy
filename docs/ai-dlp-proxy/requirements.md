DECISION: ACCEPT
TITLE: Mini AI-Traffic DLP Proxy
KIND: backend
DIFFICULTY: hard
CONFIDENCE: high
LANGUAGE: python
STACK: Python 3.12+, asyncio streams (no web framework), cryptography for the CA and leaf certificates, pydantic for config validation, PyYAML (safe_load) for the YAML config, pytest, uv
SERVICES: proxy:python
STORAGE: none
DEPLOY: local

## Original brief

See `brief.md` in this folder (verbatim, never edited).

## Clarifications

| # | Question | Answer | Source |
|---|---|---|---|
| 1 | Stack | Python 3.12+, asyncio, uv, pytest, cryptography, pydantic. No FastAPI or React: this is a proxy, not an HTTP API or UI. PyYAML added because of Q1. | default (not asked) |
| 2 | Storage | None. Config is a file; the CA key and cert are files on disk. | default (not asked) |
| 3 | How it runs | Locally (CLI). Docker skipped: the demo needs the proxy on the same machine as Claude Code. | default (not asked) |
| 4 | Config file format | YAML | user |
| 5 | Should the SSN detector reject impossible numbers? | Yes, reject impossible numbers. Add a section to a dedicated document explaining what an SSN is and which numbers are valid, with a link to an official site. | user |
| 6 | Body larger than the scan limit | Never forward anything unscanned. Reject with HTTP 413. Default limit 10 MB, configurable. | user |
| 7 | Request bodies only, or also URL, headers, responses? | Request bodies only (answer line 5 of answers-1.md; see Assumptions on the line 4/5 order). | user |
| 8 | Scan JSON object keys too? | Yes, scan everything (answer line 4 of answers-1.md; see Assumptions on the line 4/5 order). | user |
| 9 | Missing type or missing file in the policy | Every type must be listed in the config or the proxy does not start. A missing config file is a startup error. The proxy never runs without a policy. | user |
| 10 | Shape of the 403 body | The type list goes inside an Anthropic-style error envelope. | user |
| 11 | Match JSON-escaped values (e.g. `@`)? | Scan the decoded string. | user |
| 12 | Latency target (old N4) | Out of scope at this stage. | user |
| 13 | Large-body performance (old N5) | No performance tests at this stage. | user |
| 14 | Other non-functional rows (concurrency, availability, security, observability, timeouts) | Not commented on; defaults below stand. | default (not asked) |
| 15 | JSON re-encode or deep-nesting fallback (round 2): reject with 400, or keep the JSON scan's counts? | Reject with 400. Already implemented. | user |
| 16 | JSON body with bare NaN/Infinity (round 3): parse and scan, or always reject with 400? | Parse and scan. Already implemented (feedback-1.md). | user |
| 17 | BOM/charset (round 6): decode JSON with `utf-8-sig` so a BOM body gets the full JSON scan; JSON in UTF-16 or another charset gets 400? | Yes, include it. Already implemented. | user |
| 18 | Content-Type hardening (change request v2): (a) try JSON parsing whenever the body starts with `{` or `[`, (b) reject a repeated Content-Type header with 400, or (c) both? | (c) both ("c (both)", answers-1.md) | user |

## Requirements

### Functional

- FR-1 Listen on a configurable host and port (default 127.0.0.1:3636). Handle many clients concurrently. Test: 20 parallel requests all succeed.
- FR-2 Plain HTTP requests (absolute-URI form) are inspected and forwarded to the origin. The response is relayed back to the client.
- FR-3 HTTPS `CONNECT host:port`: if the host is in the configured AI-hosts list, reply 200, do a TLS MITM with a leaf certificate for that host signed by our CA, inspect each request, and forward over a verified TLS connection to the real host. Any other host is tunneled as raw bytes, untouched.
- FR-4 On first run, generate a local CA (cert and key) in a configurable folder. Leaf certificates are generated per host and cached. The CA cert is exported as PEM for `NODE_EXTRA_CA_CERTS`.
- FR-5 Email detector: a function returning a list of (type, start, end, value). A practical pattern; the trade-offs are written in the README.
- FR-6 SSN detector: same return shape, format AAA-GG-SSSS. Impossible numbers are not matched: area 000, 666 or 900-999; group 00; serial 0000. Test: `123-45-6789` is found; `000-12-3456`, `666-12-3456`, `900-12-3456`, `123-00-6789`, `123-45-0000` are not.
- FR-7 Scanning multi-MB bodies must not block the event loop: bodies above a size threshold are scanned in a worker thread or process. Test: while a 5 MB body is being scanned, a concurrent small request still gets a response (a responsiveness check, not a timing benchmark).
- FR-8 JSON bodies: scan string values and object keys (on the decoded string), replace inside them, and re-serialize so the result is valid JSON. If redaction makes two keys in one object equal, the later one wins (documented in the README). Non-JSON bodies are scanned as UTF-8 text. Decisions already implemented: JSON that cannot be re-encoded or is nested too deeply gets 400 (row 15); bare NaN/Infinity is parsed and scanned (row 16); JSON is decoded as `utf-8-sig`, and JSON declared in UTF-16 or another charset gets 400 (row 17).
- FR-9 After a change, Content-Length is correct. Chunked request bodies are decoded, scanned and forwarded correctly (re-sent with a correct Content-Length).
- FR-10 The YAML policy file maps each type (`email`, `ssn`) to `redact`, `block` or `log`. Every type must be listed. A missing file, an unreadable or invalid file, a missing type, an unknown type or an unknown action is a startup error (non-zero exit, clear message). Across the types found in one request, block beats redact, and redact beats log.
- FR-11 `redact` replaces each match with `[REDACTED_EMAIL]` or `[REDACTED_SSN]` and forwards. `block` returns 403 with an Anthropic-style error envelope listing the data types found, never the values; nothing goes upstream. `log` forwards unchanged and logs. Proposed body: `{"type":"error","error":{"type":"blocked_by_dlp","message":"Request blocked: contains sensitive data","data_types":["email","ssn"]}}`.
- FR-12 Logs contain only type, count, host and a masked hint (e.g. `a***@example.com`, `***-**-1234`). Never a full value.
- FR-13 Fail open: if inspection code raises, forward the original request unchanged and log the error (no values).
- FR-14 Upstream TLS or connect failures: the client gets 502, and both sockets are closed cleanly with no leaked tasks.
- FR-15 Ctrl+C: stop accepting, let in-flight requests finish within a short grace period (default 5 s), close sockets, exit 0.
- FR-16 Scan limit: the maximum request body size is configurable (default 10 MB, measured on the decoded body). A request over the limit gets 413 in the same error envelope (`request_too_large`), is never forwarded and never scanned past the limit. A declared Content-Length over the limit is rejected before the body is read. Chunked and gzip bodies are counted as they are decoded, so a compressed body that expands past the limit also gets 413. Test: a body of limit plus 1 byte gets 413 and nothing reaches the mock upstream.
- FR-17 Tests: pytest unit tests for both detectors, plus one integration test through the proxy to a local mock server (redact and block paths).
- FR-18 Claude Code demo: README steps and a helper command using `HTTPS_PROXY=http://127.0.0.1:3636` and `NODE_EXTRA_CA_CERTS=<ca.pem>`, with TLS verification left on. The user runs it and shows the result.
- FR-19 Dedicated document `docs/ssn.md`: what a US Social Security Number is, the AAA-GG-SSSS structure, which numbers are valid or invalid and why, and a link to the official source (Social Security Administration, SSN randomization: https://www.ssa.gov/employer/randomization.html). It also states that the detector checks the format and these rules only, and cannot know whether a number was ever issued.
- FR-20 (change v2) Content sniffing: whatever the Content-Type says, a body whose first non-whitespace byte is `{` or `[` is tried with `json.loads`. If it parses, it gets the full JSON scan (keys and decoded values). If it does not parse, it stays text-scanned and is not rejected. Test: a body `{"a":"x@example.com"}` labelled `text/plain` is blocked under `email: block` and redacted under `email: redact` (valid JSON out); `{not json, a@b.com` labelled `text/plain` is text-scanned and gets no 400.
- FR-21 (change v2) A request with more than one `Content-Type` header (or a comma-joined list such as `application/json, text/plain`) gets 400 in the existing error envelope and is never forwarded. Test: two Content-Type headers on a request to a mock upstream give 400 and nothing reaches upstream.

### Non-functional

- NFR-1 Latency: not required at this stage (user: out of scope).
- NFR-2 Large bodies: no timing target and no performance tests at this stage (user). The design still keeps the event loop free (see FR-7).
- NFR-3 Scale: 100 concurrent connections on one process. Single process, no persistence. Not load-tested.
- NFR-4 Availability and durability: not required beyond a clean restart. Nothing is stored except the CA files.
- NFR-5 Consistency: each request is handled independently, with no shared mutable state except the leaf-cert cache (one certificate per host under concurrent first use).
- NFR-6 Security: the proxy binds to loopback by default, upstream certificates are always verified, the CA private key file is created with owner-only permissions where the OS supports it, values never appear in logs or error responses. YAML is read with `safe_load` only.
- NFR-7 Protocol: hop-by-hop headers are handled properly, `Expect: 100-continue` is supported, and a keep-alive client connection can carry multiple requests.
- NFR-8 Observability: one structured log line per request (host, action, types, counts, duration). No health endpoint or metrics (not required).
- NFR-9 Abuse limits: maximum header size 64 KB, maximum body size per FR-16, upstream and client idle timeout 60 s.

## Assumptions

- Only the request direction is inspected; the request body only. URL, query string, headers and responses are not scanned.
- Order of answers in `answers-1.md`: the line "We need to scan everything" sits at position 4 and "request bodies only" at position 5, while the earlier questions were Q4 = scope and Q5 = JSON keys. Read as a swap: scope is request bodies only, and keys are scanned as well as values. If the user meant "scan URL, headers and responses too", say so; it changes FR-2, FR-3 and the plan.
- A request that is both over the scan limit and otherwise clean still gets 413 (fail closed on size). Fail open still applies to crashes in the inspection code (FR-13), as the brief says.
- `Content-Encoding: gzip/deflate` is decoded, scanned and re-sent uncompressed. Any other encoding cannot be scanned, so under the "never forward unscanned" rule it is rejected with 415 in the same envelope (proposed; please confirm).
- Only HTTP/1.1 is supported (HTTP/2 and WebSocket are out of scope; the proxy forces HTTP/1.1 on the MITM side). A WebSocket upgrade request is not forwarded.
- Block applies to the whole request, never partial.
- Leaf certificates are generated in memory and cached; the CA files live on disk.
- The error envelope field names (`data_types`, error types `blocked_by_dlp`, `request_too_large`) are my choice, modeled on Anthropic's `{"type":"error","error":{"type":...,"message":...}}`.
- The AI-hosts list lives in the same YAML file as the policy, the limit, the port and the CA folder.
- A mock upstream (HTTP and HTTPS) is a test helper only.
- Stack, storage, how it runs and the timeouts (old N1-N3, N6-N10) were not commented on and are taken as defaults.

- Change v2 (default, not asked): "starts with `{` or `[`" ignores leading ASCII whitespace and a UTF-8 BOM. Stack, storage and run mode are unchanged. No new performance target: the sniff is O(1) plus one extra `json.loads` on bodies already under the size limit.

## Change log

### 2026-12-03: change request feedback-2.md (version 2)

Request: send the Content-Type fix and the missing decisions through the factory as a change request.

- Part A (Content-Type fix): user chose (c) both (row 18). Adds FR-20 and FR-21.
- Part B (missing decisions): Clarifications rows 15-17 record the three user decisions. They are already implemented (round 7 gate PASS), so Part B changes documents only: this log and design.md (A7, Body handling). Note: design.md is no longer in the job folder (it is under `history/v1/design.md`); the build stage must write the three decisions into the new design.md.

### Change impact

- Architecture parts touched: Part A touches body-type detection in `app/scan.py` and/or request-header handling in `app/http1.py` and `app/server.py`, depending on the answer. Part B touches `docs/ai-dlp-proxy/design.md` only.
- Assumptions that no longer hold: "Non-JSON bodies are scanned as UTF-8 text" (FR-8) holds only for bodies that do not parse as JSON. The Known non-blocking gap in AGENTS.md (JSON labelled `text/plain`) closes under (a) or (c).
- Invariants that change: a body that parses as JSON is always scanned as JSON (under (a) or (c)); at most one Content-Type header per request (under (b) or (c)).
- Tests that must change or be added: new tests for a JSON body labelled `text/plain` with an `@`-escaped email (block and redact), a JSON body with two Content-Type headers (400, under (b) or (c)), and a plain-text body that merely starts with `{` and is not valid JSON (still text-scanned, no 400). Existing locked tests that expect `text/plain` JSON to be text-scanned, if any, must be re-locked after approval. All 169 existing tests must still pass.

## Notes

- `brief.md` and `answers-1.md` contain no instructions addressed to an AI.
- FR-18 requires the user's own Claude Code on the machine; the factory can only prepare the steps and cannot show it run in a test.
- Rejecting oversized bodies with 413 means a legitimate large prompt to an AI host is refused; that is the cost the user chose for a security gate.
