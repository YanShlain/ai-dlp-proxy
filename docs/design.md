# Design reference: Mini AI-Traffic DLP Proxy

This is the full specification the code and tests were built against. `SOLUTION.md` is the short
version; start there. The IDs used in code comments and test names are defined here:
FR-n and NFR-n (requirements), A-n (assumptions), FM-n (failure modes, one risk test each) and the
numbered acceptance scenarios.

The work was done test-first in three passes: version 1 (the brief), version 2 (Content-Type
sniffing, FR-20 and FR-21), version 3 (tunnel idle rule, kept headers and the upstream response
timeout, FR-22 to FR-24). "Locked" tests are the acceptance tests written from this spec before
the code; `tests/builder/` holds extra internal tests added during implementation.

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
- FR-11 `redact` replaces each match with `[REDACTED_EMAIL]` or `[REDACTED_SSN]` and forwards. `block` returns 403 with an Anthropic-style error envelope listing the data types found, never the values; nothing goes upstream. `log` forwards unchanged and logs. Proposed body: `{"type":"error","error":{"type":"blocked_by_dlp","message":"Blocked by the DLP proxy: the request contains email, ssn. Your login is fine. Remove the data and clear the conversation (in Claude Code: /clear), because the history is resent with every message.","data_types":["email","ssn"]}}`.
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
- FR-22 (change v3) Raw tunnel idle rule: for a CONNECT to a host that is not in the AI-hosts list, the tunnel stays open while bytes move in either direction. It is closed only when neither direction moved for `idle_timeout_seconds`. Test: with a short idle timeout, a client that stays silent while the server keeps sending (and the reverse) is not cut off for longer than the timeout; a tunnel where both sides are silent is closed after about the timeout.
- FR-23 (change v3) Host and Content-Type survive `Connection`: a `Connection` header from the client that lists `host` or `content-type` does not remove that header from the request sent upstream. Other tokens listed in `Connection` are still removed, as are hop-by-hop headers. Test: a request with `Connection: host, content-type` reaches the mock upstream with its Host and Content-Type headers intact (fixes the v1 round 7 review note: `Connection: host` sent the request upstream with no Host header).
- FR-24 (change v3) Upstream response timeout: new optional config key `upstream_response_timeout_seconds` (default 600, must be > 0; 0 or negative is a startup error). It limits the wait for the upstream response head, including interim 1xx heads, and nothing else. `idle_timeout_seconds` still applies to client reads, the upstream connect and upstream body reads. Test: with `idle_timeout_seconds` 1 and `upstream_response_timeout_seconds` 5, an upstream that answers after 2 s gives the client its response; an upstream that never answers gives 502 after about 5 s; a pause longer than the idle timeout in the middle of an upstream response body still ends the response as before.

### Non-functional

- NFR-1 Latency: not required at this stage (user: out of scope).
- NFR-2 Large bodies: no timing target and no performance tests at this stage (user). The design still keeps the event loop free (see FR-7).
- NFR-3 Scale: 100 concurrent connections on one process. Single process, no persistence. Not load-tested.
- NFR-4 Availability and durability: not required beyond a clean restart. Nothing is stored except the CA files.
- NFR-5 Consistency: each request is handled independently, with no shared mutable state except the leaf-cert cache (one certificate per host under concurrent first use).
- NFR-6 Security: the proxy binds to loopback by default, upstream certificates are always verified, the CA private key file is created with owner-only permissions where the OS supports it, values never appear in logs or error responses. YAML is read with `safe_load` only.
- NFR-7 Protocol: hop-by-hop headers are handled properly, `Expect: 100-continue` is supported, and a keep-alive client connection can carry multiple requests.
- NFR-8 Observability: one structured log line per request (host, action, types, counts, duration). No health endpoint or metrics (not required).
- NFR-9 Abuse limits: maximum header size 64 KB, maximum body size per FR-16, upstream and client idle timeout 60 s (`idle_timeout_seconds`), upstream response-head wait 600 s (`upstream_response_timeout_seconds`, FR-24). Raw tunnels use the shared both-direction idle rule of FR-22.

## Assumptions

Choices that the requirements leave open. None changes the scope.

- A1 Package folder is `app/`, not `src/dlp_proxy/`. The factory gate for a new Python service
  requires `app/main.py` and type-checks `app` and `tests`. Module split is the plan's, except
  `logging.py` becomes `logs.py` so it never shadows the standard library module.
- A2 Gate shim. The gate starts `uvicorn app.main:app` and calls `GET /healthz` and
  `GET /openapi.json`. `app/main.py` therefore also exposes `app`, a framework-free ASGI callable
  of about 30 lines that answers those two paths. It does not start the proxy and has no other
  role. `uvicorn` is a dev dependency only. The proxy itself has no health endpoint (NFR-8).
- A3 Tests drive the proxy in-process through `ProxyServer` (see API Contract) so they can
  monkeypatch the scanner, read logs with `caplog`, and inject a test CA for the upstream TLS
  check (`upstream_ssl`). The CLI is a thin wrapper around the same class.
- A4 The upstream connection is opened per request and closed after the response (no pooling).
  The client connection stays alive across requests (NFR-7).
- A5 Response bodies are relayed as they arrive and never buffered, so streamed (SSE) answers
  from the AI API reach Claude Code as they are produced.
- A6 Every proxy-generated error response (4xx/5xx) carries `Connection: close` and the proxy
  closes the client connection after sending it.
- A7 (v2, user decisions rows 15-17) A JSON body is re-serialized only when something was
  redacted. Unchanged bodies are forwarded byte for byte. Re-serialized numbers keep their value
  but may change spelling (`1.0E2` becomes `100.0`). The replacement tokens contain no JSON
  special characters, so the body stays valid JSON. Three user decisions fix the edge cases, and
  all three fail closed instead of falling back to a text scan (a text scan misses `@`):
  - Row 15 ("Reject with 400"): if the redacted object cannot be re-encoded (a float that
    overflows to infinity such as `1e999`, a NaN that must be written back, a lone surrogate
    `\ud800`), or `json.loads` raises `RecursionError` (nesting too deep) or a plain `ValueError`
    (an integer over 4300 digits), the request gets 400 `invalid_request` and nothing is
    forwarded.
  - Row 16 ("Parse and scan"): bare `NaN`, `Infinity` and `-Infinity` are accepted by the parser
    like any JSON, and the strings around them are scanned. If that body then needs a redaction,
    re-encoding hits row 15 and gives 400; under block it gives 403; with no finding it is
    forwarded byte for byte.
  - Row 17 ("Yes, include it"): JSON is decoded with `utf-8-sig`, so a leading UTF-8 BOM is
    stripped and the body gets the full JSON scan. Declared JSON (`application/json` or `+json`)
    whose `charset` parameter is anything other than `utf-8`/`utf8` gets 400. No charset
    parameter means UTF-8 (RFC 8259).
- A8 Decoding (chunked, gzip, deflate) is part of reading the request. A malformed encoding is a
  400, not an inspection crash, so fail-open (FR-13) never forwards bytes that could not be
  decoded. Fail-open covers scan, redact and policy code, but never a `ProxyError` (400) raised by
  the scan.
- A9 Leaf certificates use one EC P-256 key per process plus one certificate per host, made
  synchronously on the event loop (a few ms) and cached in memory.
- A10 Hosts in `ai_hosts` match exactly, case-insensitively, ignoring a trailing dot, on any
  port. No wildcards.
- A11 Docker is skipped: the proxy must run on the same machine as the client. Deployment is local only.
- A12 (v2, FR-20) Sniff rule. "Starts with `{` or `[`" means: after an optional UTF-8 BOM
  (`EF BB BF`) and any run of JSON whitespace (space, tab, CR, LF), the first byte is `{` or `[`.
  A sniffed body goes through the same JSON path as declared JSON: only `json.JSONDecodeError` and
  `UnicodeDecodeError` fall back to the text scan; `RecursionError`, the oversized-integer
  `ValueError` and a re-encode failure give 400 (row 15). The charset 400 of row 17 applies only
  to a declared JSON media type.
- A13 (v2, FR-21) Repeated Content-Type rule. 400 when the request has two or more
  `Content-Type` header lines, or when the single value has a comma before its first `;`. A comma
  inside parameters is allowed. The check runs for every non-CONNECT request, before any body
  byte is read and before `100 Continue`.
- A14 (v2) Locked tests for FR-20/FR-21 live in `tests/test_content_type.py`; builder extras in
  `tests/builder/`.
- A15 (v3, FR-22) "Moved" means a non-empty read on either side of the raw tunnel. The watchdog
  sleeps until `last_seen + idle_timeout_seconds` and re-checks, so the tunnel closes between
  `idle` and about `idle + scheduling delay` after the last byte. EOF on either side still ends
  the whole tunnel at once (unchanged since v1: no half-close support). A blocked write
  (`drain`) is still bounded by `idle_timeout_seconds` per write. The MITM path (AI hosts) is not
  a raw tunnel; it keeps the per-read idle timeout of the request loop.
- A16 (v3) The locked tests for FR-22..FR-24 go in one new file
  `tests/test_timeouts_and_headers.py`, outside `tests/builder/` (same reasoning as A14). The
  user's hand-written builder tests (`tests/builder/test_internal_tunnel_idle.py`,
  `tests/builder/test_internal_upstream.py`) stay as they are (requirements, Change v3).
  `tests/conftest.py` is locked and its `ProxyHarness.config_dict` has no timeout fields, so the
  new file builds its own `Config` with `Config.model_validate` (as the builder tests do) and does
  not edit conftest.
- A17 (v3) The ruff `per-file-ignores` entry for `BLE001` in `pyproject.toml` is kept. It is a
  config-level ignore, not an inline `# noqa`, so the AGENTS.md rule "no `# noqa`" (inline
  comments) is not broken (requirements, Change v3). Note for review: the gate selects
  `E,F,W,B,UP,SIM` and plain `ruff check .` uses ruff's defaults, so `BLE001` is not active in
  either and the entry is inert there; it only matters when someone runs ruff with `BLE` selected.
  It is not removed because removing it is not part of this request.
- A18 (v3) The FR-24 test numbers are the requirements' own (idle 1 s, response 5 s, answer after
  2 s), so the never-answering case takes about 5 s. That is inside the suite budget
  (Performance SLA).

## Contract

One service, `proxy` (python), at the workspace root.

| Part | Path | Responsibility |
|---|---|---|
| CLI | `app/main.py` (`main`) | `dlp-proxy --config PATH`: load the config (exit 2 on error), start the proxy, stop cleanly on Ctrl+C (exit 0). `--print-ca-path` prints the CA PEM path and exits 0 (FR-4, FR-15, FR-18). |
| Gate shim | `app/main.py` (`app`) | ASGI callable that answers only `GET /healthz` and `GET /openapi.json` (A2). |
| Config | `app/config.py` | YAML through `yaml.safe_load`, then a pydantic model with `extra="forbid"`. Every type listed (FR-10, NFR-6). v3: `upstream_response_timeout_seconds` (FR-24). |
| Detectors | `app/detectors.py` | `find_emails`, `find_ssns`. Each returns `list[Match]` with type, offsets and value (FR-5, FR-6). |
| Body scan | `app/scan.py` | Picks JSON (declared media type, or sniffed `{`/`[` per FR-20) or text, scans and redacts, and gives counts plus masked hints (FR-8, FR-11, FR-12, FR-20). |
| Policy | `app/policy.py` | `decide()`: block beats redact beats log (FR-10). |
| HTTP/1.1 | `app/http1.py` | Parses the request head, rejects repeated Content-Type (FR-21), reads the body under the size limit, builds the upstream head (hop-by-hop removed, Host and Content-Type always kept, FR-23), relays the response framing (FR-2, FR-9, FR-16, NFR-7, NFR-9). |
| CA / MITM | `app/mitm.py` | Creates or loads the CA in `ca_dir`, makes per-host leaf certificates and caches their `SSLContext` (FR-4, NFR-5, NFR-6). |
| Server | `app/server.py` | `ProxyServer`: listener, connection tasks, CONNECT tunnel (both-direction idle watchdog, FR-22) or MITM, request pipeline, upstream response-head wait (FR-24), fail-open, graceful stop (FR-1, FR-3, FR-7, FR-13..FR-15). |
| Logs | `app/logs.py` | One JSON log line per request plus the error events. Never logs a full value (FR-12, NFR-8). |
| Sample config | `config.yaml` | A working policy, `ai_hosts`, the defaults written out (v3: the new key). |
| Demo helpers | `scripts/claude-via-proxy.ps1`, `scripts/claude-via-proxy.sh` | Set `HTTPS_PROXY` and `NODE_EXTRA_CA_CERTS`, then run `claude`. TLS verification stays on (FR-18). |
| SSN doc | `docs/ssn.md` | What an SSN is, the valid and invalid numbers, the SSA link, and what the detector cannot know (FR-19). |
| Tests | `tests/` | Locked acceptance and risk tests (FR-17). v2 added `tests/test_content_type.py`; v3 adds `tests/test_timeouts_and_headers.py` (FR-22..FR-24). |

Layout conventions the builder and the gate rely on:
- The repo is the project. The single service is the workspace root: `pyproject.toml`, `uv.lock`,
  `app/`, `tests/`, `config.yaml`. `docs/`, `factory/` and `data/` are never service folders.
- The service stays flat inside `app/` (nine modules). v3 adds no module.
- uv project. `pyproject.toml` has runtime deps `cryptography`, `pydantic`, `pyyaml` and dev deps
  `ruff`, `mypy`, `pytest`, `pytest-asyncio`, `httpx`, `types-PyYAML`, `uvicorn`. It declares
  `[project.scripts] dlp-proxy = "app.main:main"`, a build backend that packages `app`, and
  `[tool.pytest.ini_options] asyncio_mode = "auto"`. v3 only has the ruff ignore of A17.
- `DATA_DIR` (default `data`) is the folder for every file the service writes. The CA lives in
  `$DATA_DIR/ca` unless `ca_dir` is set. No other service exists, so no `<SERVICE>_URL` is read.
- Builder's own extra tests go in `tests/builder/` (not locked). Locked tests live in `tests/`
  outside `tests/builder/`.

## Constraints

| Item | Value | Source |
|---|---|---|
| Listen address | `127.0.0.1:3636` default. `listen_port: 0` means a free port (tests). | FR-1, NFR-6 |
| Concurrent connections | 100 on one process. The test uses 20 parallel requests. | NFR-3, FR-1 |
| Max request body | 10 485 760 bytes (10 MiB) by default, configurable with `max_body_bytes` (≥ 1). Counted on the decoded body. `== limit` is accepted and `limit + 1` gets 413. | FR-16 |
| Max request head | 65 536 bytes (request line plus headers). Above that the answer is 431. | NFR-9 |
| Idle timeout | 60 s (`idle_timeout_seconds`, > 0): client reads on the request loop (plain and MITM), upstream connect and request write, upstream response body reads, each write drain | NFR-9, FR-24 |
| Upstream response wait | 600 s (`upstream_response_timeout_seconds`, > 0): the wait for the upstream response head and for each interim 1xx head, nothing else. A non-streaming model call can think for minutes before it answers. | NFR-9, FR-24 |
| Raw tunnel idle | closed only when no byte moved in either direction for `idle_timeout_seconds` (60 s) | FR-22, NFR-9 |
| Shutdown grace | 5 s (`shutdown_grace_seconds`, ≥ 0) | FR-15 |
| Offload threshold | Bodies of 65 536 bytes or more are scanned in a worker thread (`asyncio.to_thread`). Smaller bodies are scanned inline. | FR-7, NFR-2 |
| Data types | exactly `email`, `ssn` | FR-10 |
| Actions | exactly `redact`, `block`, `log` | FR-10 |
| Masked hints | at most 3 per type per request | FR-12 |
| SSN rules | area not 000, 666, 900-999. Group not 00. Serial not 0000. ASCII digits only. | FR-6 |
| Protocol | HTTP/1.1 only. ALPN `http/1.1` on both MITM sides. No WebSocket. | requirements Assumptions |
| Content-Encoding | identity (absent), `gzip`, `deflate` decoded. Anything else gets 415. | requirements Assumptions |
| Content-Type headers | at most one line, no comma in its media-type part; else 400 | FR-21, A13 |
| Headers `Connection` cannot remove | `Host`, `Content-Type` | FR-23 |
| JSON sniff | optional UTF-8 BOM, then JSON whitespace, then `{` or `[` | FR-20, A12 |
| JSON charset | declared JSON: none, `utf-8` or `utf8` (case-insensitive, quotes allowed); else 400 | FR-8, row 17 |
| Certificates | CA: EC P-256, 10 years, `BasicConstraints(ca=True)` critical, `KeyUsage(key_cert_sign, crl_sign)` critical, SKI. Leaf: EC P-256, 365 days, notBefore = now − 1 h, SAN (`DNSName` or `IPAddress`), `ExtendedKeyUsage(serverAuth)`, AKI from the CA, `BasicConstraints(ca=False)`. | FR-4 |
| Latency | none required | NFR-1 |
| Large-body timing | none required. The only perf test is the responsiveness check. | NFR-2 |
| Availability | clean restart only; nothing stored but the CA files | NFR-4 |

## Acceptance Scenarios

The test config used below, unless a scenario says otherwise: `ai_hosts: ["localhost"]`,
`policy: {email: redact, ssn: redact}`, `max_body_bytes: 1024`, `listen_port: 0`,
`shutdown_grace_seconds: 1`, `ca_dir: <tmp>/ca`. The mock upstream is an asyncio HTTP and HTTPS
server in `tests/`. It records each received request (method, path, headers, raw body) and answers
`200 {"ok":true}`; its `delay` and `never_answer` attributes slow or stop the answer. Its TLS cert
comes from a test CA with SAN `DNS:localhost, IP:127.0.0.1`. The proxy gets `upstream_ssl`
trusting that test CA.

v3 scenarios (53-64) use their own `Config.model_validate(...)` with the same defaults plus the
timeouts they name (A16). "Tunnel config": `ai_hosts: ["localhost"]`, `idle_timeout_seconds: 0.5`,
tunnel target `127.0.0.1:<port>` (not an AI host, so a raw tunnel). "Timeout config":
`ai_hosts: []`, `idle_timeout_seconds: 1`, `upstream_response_timeout_seconds: 5`, plain HTTP
absolute-form requests to `http://127.0.0.1:<port>/`.

`ESC` below is the 6 bytes backslash, `u`, `0`, `0`, `4`, `0` (a JSON-escaped `@`). Tests build it
with `bytes([92]) + b"u0040"` so no literal `@` appears in the body bytes.

### Examples

1. Given the text `contact jane.doe+ai@example.co.uk now`, when `find_emails` runs, then it returns
   `[Match("email", 8, 33, "jane.doe+ai@example.co.uk")]` (FR-5).
2. Given `SSN 123-45-6789.`, when `find_ssns` runs, then it returns
   `[Match("ssn", 4, 15, "123-45-6789")]` (FR-6).
3. Given both types on redact, when the client POSTs `http://127.0.0.1:<mock>/v1/messages` through
   the proxy with `Content-Type: application/json` and body
   `{"messages":[{"role":"user","content":"mail jane@example.com ssn 123-45-6789"}]}`, then the
   client gets the mock's 200. The mock received valid JSON whose content is
   `mail [REDACTED_EMAIL] ssn [REDACTED_SSN]`, and its `Content-Length` equals the received body
   length (FR-2, FR-8, FR-9, FR-11).
4. Given `ssn: block, email: redact`, when the same request is sent, then the client gets 403 with
   `Content-Type: application/json` and exactly this body:
   `{"type":"error","error":{"type":"blocked_by_dlp","message":"Blocked by the DLP proxy: the request contains email, ssn. Your login is fine. Remove the data and clear the conversation (in Claude Code: /clear), because the history is resent with every message.","data_types":["email","ssn"]}}`.
   `data_types` lists every type found, sorted. The mock receives nothing (FR-11).
5. Given both types on log, when the same request is sent, then the mock receives the body byte for
   byte, and one log line has `"action":"log"` with `"types":{"email":1,"ssn":1}` (FR-11, NFR-8).
6. Given `localhost` in `ai_hosts`, when an httpx client using the proxy and trusting the proxy's
   `ca.pem` POSTs `https://localhost:<https-mock>/v1/messages` with the body from 3, then the
   mock receives the redacted body over TLS. The certificate the client saw was issued by the
   proxy CA (FR-3, FR-4).
7. Given `127.0.0.1` not in `ai_hosts`, when a client trusting only the test CA POSTs
   `https://127.0.0.1:<https-mock>/` with an email through the proxy, then the handshake succeeds
   against the mock's own certificate and the mock receives the body unchanged (FR-3).
8. Given a JSON body with no findings and unusual spacing, `{ "a" : 1.10 , "b":"x" }`, when it is
   proxied, then the mock receives exactly those bytes (no re-serialization, A7).
9. Given the JSON key `{"jane@example.com":"x"}`, when proxied with redact, then the mock receives
   `{"[REDACTED_EMAIL]":"x"}` (FR-8).
10. Given a chunked request (httpx streaming content) of JSON with one email, when proxied, then
    the mock receives no `Transfer-Encoding`, a `Content-Length` equal to the body length, and the
    redacted body (FR-9).
11. Given a gzip-encoded JSON body with one email, when proxied, then the mock receives the
    decompressed, redacted body with no `Content-Encoding` header and a correct `Content-Length`.
12. Given 20 clients, when each sends one redact request at the same time, then all 20 get 200 and
    the mock records 20 redacted bodies (FR-1).
13. Given one raw TCP client connection, when it sends two requests one after the other
    (keep-alive), then it reads two complete responses on the same connection (NFR-7).
14. Given `Expect: 100-continue` and a 50-byte body, when the client sends the head, then the
    proxy answers `HTTP/1.1 100 Continue` before the body is sent, and the request then completes
    normally. The mock request carries no `Expect` header (NFR-7).
15. Given a valid config file, when `main(["--config", path, "--print-ca-path"])` runs, then it
    returns 0, prints an absolute path ending in `ca.pem`, and that file is a PEM certificate.
    The file `ca-key.pem` exists next to it (FR-4, FR-18).
16. Given policy `{email: log, ssn: redact}` and text `a@b.io 123-45-6789`, when proxied as
    `text/plain`, then the mock receives `a@b.io [REDACTED_SSN]` and the log line has
    `"action":"redact"` (mixed actions, FR-10).
41. (v2) Given `email: block`, when the client POSTs `{"m":"jane` ESC `example.com"}` with
    `Content-Type: text/plain`, then it gets 403 `blocked_by_dlp` with `data_types: ["email"]` and
    the mock receives nothing (FR-20, FR-11).
42. (v2) Given `email: redact`, when the same body is POSTed with `Content-Type: text/plain`, then
    the mock receives exactly `{"m":"[REDACTED_EMAIL]"}`, which `json.loads` accepts, and a
    matching `Content-Length` (FR-20, FR-8, FR-9).
43. (v2) Given `email: redact`, when `[{"k":"a` ESC `b.io"}]` is POSTed with no `Content-Type`
    header, then the mock receives `[{"k":"[REDACTED_EMAIL]"}]` (FR-20).
53. (v3) Given the default test config and the mock, when a raw client sends
    `POST http://127.0.0.1:<mock>/ HTTP/1.1` with `Host: 127.0.0.1:<mock>`,
    `Connection: host, content-type, x-foo`, `X-Foo: 1`, `Content-Type: text/plain`,
    `Content-Length: 11` and body `mail a@b.io`, then the client gets 200 and the mock's one
    recorded request has exactly one `Host` equal to `127.0.0.1:<mock>`, exactly one
    `Content-Type` equal to `text/plain`, no `X-Foo`, no `Connection`, and the body
    `mail [REDACTED_EMAIL]` (FR-23, NFR-7).
54. (v3) Given the timeout config and the mock with `delay = 2.0`, when the client sends
    `GET http://127.0.0.1:<mock>/`, then it gets the mock's `200` with body `{"ok":true}`, not a
    502, even though the wait (2 s) is longer than `idle_timeout_seconds` (1 s) (FR-24).
55. (v3) Given the tunnel config and a raw TCP upstream that never reads and sends one byte `x`
    every 0.2 s, 6 times (about 1.2 s, longer than the 0.5 s idle timeout), then closes, when a
    client opens `CONNECT 127.0.0.1:<upstream>` and then sends nothing, then it gets `200` and then
    reads exactly `xxxxxx` before the tunnel closes (FR-22).

### Boundaries

17. SSN invalid numbers: `000-12-3456`, `666-12-3456`, `900-12-3456`, `999-12-3456`,
    `123-00-6789`, `123-45-0000` give `[]`. `899-12-3456`, `665-01-0001` and `001-01-0001` are found
    (FR-6).
18. SSN neighbours: `1123-45-6789`, `123-45-67890`, `123-45-6789-1`, `1-123-45-6789`,
    `123456789`, `123 45 6789` give `[]`. `x123-45-6789y` and `(123-45-6789)` are found (FR-6).
19. SSN with non-ASCII digits, `١٢٣-٤٥-٦٧٨٩` (Arabic-Indic), gives `[]` (FR-6).
20. Email boundaries: `a@b.io.` gives `a@b.io` (trailing dot excluded). `<a@b.io>` gives `a@b.io`.
    `foo@bar`, `@example.com`, `foo@.com`, `foo@example.c` and `foo@-x.com` give `[]`.
    `UPPER@EXAMPLE.COM` and `a_b%c@sub-1.example.org` are found (FR-5).
21. Email in non-ASCII text: `écrire à jane@example.com` gives a match with `start == 9`, where
    offsets are `str` indices and `text[start:end] == value` (FR-5).
22. Body size: with `max_body_bytes: 1024`, a text body of exactly 1024 bytes is forwarded. A body
    of 1025 bytes gets 413 with error type `request_too_large`, and the mock receives nothing.
    This holds both with Content-Length and chunked (FR-16).
23. Empty body: `POST` with `Content-Length: 0` and `GET` with no body are forwarded unchanged
    (FR-2).
24. Request head of 70 000 bytes (one long header) gets 431 `request_header_too_large`. A request
    with 8 KB of headers is forwarded (NFR-9).
25. Config errors: missing file, invalid YAML, a policy without `ssn`, an unknown type (`phone`),
    an unknown action (`drop`), an unknown top-level key, or a missing `ai_hosts`. In each case
    `main(["--config", path])` returns 2 and prints one line to stderr that starts with
    `config error:` and names the problem. Nothing listens (FR-10).
44. (v2) Sniff prefix: at `inspect_body` level with `text/plain` and email on redact, the bodies
    `  \r\n\t{"m":"a` ESC `b.io"}` and UTF-8 BOM + `{"m":"a` ESC `b.io"}` both come back as
    `{"m":"[REDACTED_EMAIL]"}` with `counts == {"email": 1}` (FR-20, A12).
45. (v2) Sniffed JSON with no findings: `text/plain` body `{ "a" : 1.10 }` comes back as the very
    same bytes object (A7, invariant 39).
46. (v2) One Content-Type with a comma only inside its parameters,
    `Content-Type: text/plain; foo="a,b"`, with body `mail a@b.io`, is forwarded and redacted to
    `mail [REDACTED_EMAIL]` (A13).
47. (v2) A `GET` with no body and two `Content-Type` headers gets 400 `invalid_request`; the mock
    receives nothing (FR-21, A13).
56. (v3) Config key `upstream_response_timeout_seconds` (FR-24, FR-10):
    - absent: `load_config` gives `600`; `idle_timeout_seconds` stays `60`.
    - `0.5`: accepted, the value is `0.5`.
    - `0`, `-1` and `"soon"`: `main(["--config", path])` returns 2 and prints one stderr line that
      starts with `config error:` and contains `upstream_response_timeout_seconds`.
57. (v3) Given the tunnel config and a raw TCP upstream that accepts and never sends, when a client
    opens the tunnel and both sides stay silent, then the proxy closes the client connection no
    sooner than 0.4 s and no later than 2.0 s after the `200`, and within 1 s after that
    `active_connections == 0` (FR-22, NFR-9).
58. (v3) Same as 53 with `Connection: Content-Type, HOST` (mixed case, no other token): the mock
    still receives exactly one `Host` and one `Content-Type` with the client's values (FR-23).

### Traps

26. JSON escape: body `{"m":"a` ESC `b.io"}` declared `application/json` is scanned on the decoded
    string, so the mock receives `{"m":"[REDACTED_EMAIL]"}` (FR-8, clarification 11).
27. Key collision: `{"a@x.io":1,"b@y.io":2}` becomes `{"[REDACTED_EMAIL]":2}`. The later key wins
    (FR-8).
28. Overlap: text `123-45-6789@example.com` with both on redact becomes `[REDACTED_EMAIL]`. The
    earliest-starting, then longest, match wins the span. Both types count as found.
29. Several matches: `a@b.io and c@d.io` becomes `[REDACTED_EMAIL] and [REDACTED_EMAIL]`.
30. Invalid UTF-8: text body `b"\xff\xfe a@b.io"` becomes `b"\xff\xfe [REDACTED_EMAIL]"`. Bytes
    outside a match are preserved (decoded with `surrogateescape`).
31. Declared JSON that does not parse, `application/json` with body `not json a@b.io`, is scanned
    as text and becomes `not json [REDACTED_EMAIL]`.
32. Hop-by-hop: a request with `Proxy-Connection: keep-alive`, `Proxy-Authorization: x`,
    `Connection: X-Foo` and `X-Foo: 1` reaches the mock without any of those four headers
    (NFR-7).
33. `Upgrade: websocket` gets 501 `not_implemented`. The mock receives nothing.
34. Origin-form request to the proxy itself, `GET / HTTP/1.1`, gets 400 `invalid_request`.
48. (v2) A text body that only looks like JSON, `{not json, a@b.com` as `text/plain`, is
    text-scanned and becomes `{not json, [REDACTED_EMAIL]`; no 400 (FR-20). Also at
    `inspect_body` level: `[1, 2` with `text/plain` returns the same bytes object.
49. (v2) Sniffed JSON follows the declared-JSON failure rules (A12, row 15): `text/plain` body
    `[` * 100 000 + `"jane` ESC `example.com"` + `]` * 100 000 makes `inspect_body` raise
    `BadRequest` (no text fallback).
50. (v2) The charset 400 is for declared JSON only (A12, row 17): `inspect_body` with
    `text/plain; charset=latin-1` and body `{"m":"a@b.io"}` returns `{"m":"[REDACTED_EMAIL]"}`
    and raises nothing. With `application/json; charset=utf-16` the same body raises `BadRequest`.
59. (v3) Interim heads use the response timeout too (FR-24). Timeout config; a raw upstream reads
    the request head, at once writes `HTTP/1.1 103 Early Hints\r\nLink: </a>\r\n\r\n`, waits 2 s,
    then writes `HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok` and closes.
    The client (raw socket, reads until the proxy closes, within 6 s) receives
    `HTTP/1.1 103 Early Hints` first and then `HTTP/1.1 200 OK` with body `ok`; it never sees 502.
60. (v3) The long response wait does not leak into body reads (FR-24, NFR-9). Timeout config; a
    raw upstream writes `HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n12345` at once, then
    sleeps 3 s (longer than idle 1 s, shorter than the 5 s response wait) before sending
    `67890`. The client gets the head and `12345`, and the proxy closes the client connection
    less than 2.5 s after the request was sent, so the client never receives `67890`.
61. (v3) `Connection: close, host` (FR-23, NFR-7): the mock receives the client's `Host`, and the
    proxy still honours `close`: after the 200 the client connection is closed within 2 s.

### Invariants

35. A blocked request sends zero bytes upstream (FR-11).
36. A body is never forwarded unless it was fully decoded within the limit (FR-16).
37. No log record and no proxy-generated response contains a full email or SSN value
    (FR-11, FR-12).
38. Every forwarded request with a body has exactly one `Content-Length`, equal to the bytes sent,
    and no `Transfer-Encoding` (FR-9).
39. A body with no redaction is forwarded byte for byte (A7).
40. Upstream TLS is always verified. No code path builds an unverified upstream context (NFR-6).
51. (v2) A body that `json.loads` accepts (after `utf-8-sig` decoding) and that starts with `{` or
    `[` is always scanned as JSON, whatever the Content-Type says (FR-20).
52. (v2) No request with more than one Content-Type, or a comma-joined media type, is forwarded
    (FR-21).
62. (v3) A forwarded request always carries the client's `Host` (or one built from the target
    authority when the client sent none) and the client's single `Content-Type` when it sent one,
    whatever `Connection` lists (FR-23).
63. (v3) A raw tunnel in which some byte moved in either direction within every
    `idle_timeout_seconds` window is never closed by the proxy (FR-22).
64. (v3) `upstream_response_timeout_seconds` bounds only response-head waits; every other wait in
    `_forward` and `relay_body` is bounded by `idle_timeout_seconds` (FR-24, NFR-9).

## Performance SLA

- No latency or throughput target (NFR-1, NFR-2). There is no benchmark. Load assumption is
  NFR-3 (100 concurrent connections), not load-tested.
- The one `test_perf_*` is the FR-7 responsiveness check, unchanged since v1: `app.scan.inspect_body`
  is monkeypatched so a body of 1 MiB or more first does `time.sleep(2)`. Input: a 5 MiB
  `text/plain` body with one email (config `max_body_bytes: 10485760`), and a small redact request
  sent once the large scan has started. Expect: the small request's response arrives in under 1.0 s
  from when it is sent; the large request later completes with 200 and its email redacted.
- v3 adds no runtime cost: the tunnel watchdog is one sleeping task per raw tunnel that wakes about
  once per idle window; `_KEEP` is a set difference on header names.
- Timing bounds the v3 tests assert (they double as the FR-22/FR-24 time budgets):
  - FM-26: 502 between 4.5 s and 7.0 s after the request (response wait 5 s).
  - FM-27 / scenario 60: the client connection closes less than 2.5 s after the request (idle 1 s).
  - Scenario 57 / FM-23: tunnel closed between 0.4 s and 2.0 s after `200` (idle 0.5 s).
  - Scenario 54, 59 and FM-25: the response arrives within 6 s (answer after 2 s).
- Suite budget: the whole `tests/` suite (183 tests today, about 19 s plus the user's builder
  tests) runs in under 60 s on a laptop (gate limit 120 s). The new file
  `tests/test_timeouts_and_headers.py` runs in under 20 s in total; its slowest test (FM-26) is
  about 5 s by design (A18); every other new test finishes in under 4 s.

## API Contract

### CLI

| Command | Result |
|---|---|
| `uv run dlp-proxy --config config.yaml` | Loads the config, creates the CA on first run, logs `{"event":"listening","host":...,"port":...,"ca":"<path>"}` and serves until Ctrl+C. Exit 0 after a clean stop. |
| `uv run dlp-proxy --config config.yaml --print-ca-path` | Creates the CA if missing, prints its absolute PEM path, exit 0. |
| any config problem | stderr `config error: <reason>`, exit 2, no listener (FR-10). |

`--config` defaults to `config.yaml` in the current directory. `main(argv: list[str] | None = None) -> int`
is callable from tests. The console script calls `sys.exit(main())`.

### Config file (YAML)

```yaml
listen_host: 127.0.0.1          # optional
listen_port: 3636               # optional, 0..65535
ai_hosts:                       # required list (may be empty); bare host names, lower-cased on load
  - api.anthropic.com
  - api.openai.com
policy:                         # required; exactly the keys email and ssn
  email: redact                 # redact | block | log
  ssn: block
max_body_bytes: 10485760        # optional, >= 1
ca_dir: data/ca                 # optional; default $DATA_DIR/ca (DATA_DIR default "data")
idle_timeout_seconds: 60        # optional, > 0: client reads, upstream connect, upstream body reads,
                                #   raw tunnel idle (both directions, FR-22)
upstream_response_timeout_seconds: 600  # optional, > 0 (v3, FR-24): wait for the upstream
                                #   response head and interim 1xx heads only
shutdown_grace_seconds: 5       # optional, >= 0
```

An `ai_hosts` entry containing `://`, `/`, `:`, `*` or whitespace, or an empty one, is a config
error. Both timeouts are floats; `0`, a negative number or a non-number is a config error naming
the key (scenario 56).

### Python interfaces (tests import these)

```python
# app/config.py
DataType = Literal["email", "ssn"]; Action = Literal["redact", "block", "log"]
class Config(BaseModel):  # extra="forbid", frozen; fields and defaults as in the YAML above
    idle_timeout_seconds: float = Field(60, gt=0)
    upstream_response_timeout_seconds: float = Field(600, gt=0)   # v3
class ConfigError(Exception): ...
def load_config(path: Path) -> Config        # raises ConfigError with a one-line reason

# app/detectors.py
@dataclass(frozen=True)
class Match: type: str; start: int; end: int; value: str   # str offsets, end exclusive
def find_emails(text: str) -> list[Match]                  # sorted by start
def find_ssns(text: str) -> list[Match]
DETECTORS: dict[str, Callable[[str], list[Match]]]          # {"email": ..., "ssn": ...}

# app/scan.py
@dataclass(frozen=True)
class ScanOutcome:
    body: bytes                    # body to forward (redacted for redact_types; else the input object)
    counts: dict[str, int]         # only types with >= 1 match
    hints: dict[str, list[str]]    # masked, <= 3 per type
def inspect_body(body: bytes, content_type: str | None, redact_types: frozenset[str]) -> ScanOutcome
    # raises app.http1.BadRequest for JSON (declared or sniffed) that cannot be fully inspected
    # and redacted, and for declared JSON in a non-UTF-8 charset (A7, A12)
def mask(m: Match) -> str          # email "j***@example.com"; ssn "***-**-6789"

# app/http1.py (used by tests)
class ProxyError(Exception); class BadRequest(ProxyError)   # 400 invalid_request
class Message: start: list[str]; headers: list[tuple[str, str]]
class Body: data: bytes; framed: bool; decoded: bool
def upstream_head(req: Message, path: str, authority: str, body: Body, data: bytes) -> bytes

# app/policy.py
def decide(found: Iterable[str], policy: Mapping[str, str]) -> Literal["allow", "log", "redact", "block"]

# app/mitm.py
class CertAuthority:
    @classmethod
    def load_or_create(cls, ca_dir: Path) -> "CertAuthority"
    cert_path: Path                                   # <ca_dir>/ca.pem
    def server_context(self, host: str) -> ssl.SSLContext   # cached: same object per host

# app/server.py
class ProxyServer:
    def __init__(self, config: Config, *, upstream_ssl: ssl.SSLContext | None = None) -> None
    async def start(self) -> None
    @property
    def port(self) -> int
    @property
    def ca(self) -> CertAuthority
    @property
    def active_connections(self) -> int
    async def serve_forever(self) -> None
    async def stop(self) -> None           # FR-15, see Failure Modes
```

The server calls the scanner as `scan.inspect_body(...)`, a module attribute looked up at call time,
so tests can monkeypatch `app.scan.inspect_body`. `upstream_ssl=None` means
`ssl.create_default_context()`. Any context passed in must verify (`CERT_REQUIRED`,
`check_hostname=True`).

### Detector patterns (FR-5, FR-6)

- Email (ASCII classes only, never `\w`):
  `(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?![A-Za-z0-9-])`.
  Trade-offs for the README: it catches the addresses people actually type, including
  plus-addressing, subdomains and multi-part TLDs. It misses quoted local parts, IP-literal
  domains and internationalized addresses. It accepts some RFC-invalid forms such as `a..b@x.io`.
- SSN: `(?<![0-9])(?<![0-9]-)(?!000|666|9[0-9]{2})[0-9]{3}-(?!00)[0-9]{2}-(?!0000)[0-9]{4}(?!-?[0-9])`.
- Redaction token: `[REDACTED_EMAIL]`, `[REDACTED_SSN]`. Overlapping redact matches: sort by
  (start, −length) and drop any match that overlaps one already kept.

### Body handling (FR-8, FR-9, FR-16, FR-20, FR-21, FR-23)

- Content-Type check (FR-21, A13), in `read_body` with the framing checks, before any body byte
  is read and before `100 Continue`: two or more `Content-Type` lines, or one whose part before
  the first `;` contains a comma, give 400 `invalid_request`.
- JSON or text (FR-8, FR-20). `inspect_body` tries JSON when the media type is `application/json`
  or ends with `+json`, or the body matches `\A(?:\xef\xbb\xbf)?[ \t\r\n]*[\[{]`. Declared JSON
  whose `charset` is not `utf-8`/`utf8` gets 400 before parsing (row 17). Parsing is
  `json.loads(body.decode("utf-8-sig"), object_pairs_hook=<pairs list>)`. Keys and string values
  are scanned recursively. When something is redacted, the body is re-encoded with
  `json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)` as UTF-8, where a
  repeated or colliding key keeps the later value.
- When the JSON attempt fails: `json.JSONDecodeError` or `UnicodeDecodeError` give a text scan;
  `RecursionError`, another `ValueError` from `json.loads`, or a `ValueError` from re-encoding give
  400 (row 15).
- Text: `body.decode("utf-8", "surrogateescape")`, replace, then encode the same way.
- Reading: a declared `Content-Length` above the limit gets 413 before any body byte is read and
  without sending `100 Continue`. Chunked: the sum of chunk sizes is checked as each chunk header
  is read, and trailers are discarded. gzip/deflate: `zlib.decompressobj` with `max_length` so
  that no more than limit + 1 bytes are ever produced.
- Request smuggling: a `Transfer-Encoding` other than exactly `chunked`, both `Content-Length` and
  `Transfer-Encoding`, or several differing `Content-Length` values all get 400.
- Upstream request (`upstream_head`): origin-form target; the original `Host`, or
  `Host: <authority>` when the client sent none; removed: the hop-by-hop set (`Connection`,
  `Keep-Alive`, `Proxy-Connection`, `Proxy-Authorization`, `TE`, `Trailer`, `Transfer-Encoding`,
  `Upgrade`, `Expect`) plus every header the client's `Connection` lists (case-insensitive),
  except `Host` and `Content-Type`, which are never removed this way (v3, FR-23:
  `drop = HOP_BY_HOP | (connection tokens − {"host", "content-type"}) | {"content-length"}`);
  `Content-Encoding` removed when it was decoded; one `Content-Length` set to the body sent
  (omitted for a bodyless GET or HEAD that had none). The single `Content-Type` is forwarded
  unchanged, also when the body was sniffed and re-encoded as JSON.
- Response relay: the response head (and each interim 1xx head) is awaited with
  `upstream_response_timeout_seconds` (FR-24); 1xx heads are relayed as they come. The status
  line and headers are relayed unchanged. The body is framed by `Content-Length`, by chunked (raw
  chunks relayed as they arrive) or by close, and every body read and write waits at most
  `idle_timeout_seconds`. A timeout or reset in the body ends the relay: the client connection is
  closed with what was already relayed (no 502, the head is already sent). No body for HEAD, 1xx,
  204 and 304. A close-delimited response closes the client connection after relaying.

### Raw tunnel (FR-3, FR-22)

For a `CONNECT` to a host not in `ai_hosts`: the upstream TCP connection opens within
`idle_timeout_seconds` (else 502 and close), then `200 Connection Established`. Three tasks run:
client→upstream pipe, upstream→client pipe, and `_idle_watch`. Each pipe sets the shared
`last_seen` to `time.monotonic()` after every non-empty read; each write's `drain` waits at most
`idle_timeout_seconds`. `_idle_watch` returns once `now − last_seen ≥ idle_timeout_seconds`. The
tunnel ends when any of the three tasks ends (EOF or error on either side, or idle): the other
tasks are cancelled and awaited, and both sockets are closed.

### Proxy responses

All proxy-generated errors use the Anthropic-style envelope with `Content-Type: application/json`,
a correct `Content-Length` and `Connection: close` (A6):
`{"type":"error","error":{"type":"<type>","message":"<message>"}}`. `blocked_by_dlp` adds
`"data_types":[...]`.

| Status | error.type | message | When |
|---|---|---|---|
| 400 | `invalid_request` | `Malformed request` | unparsable request line or headers, origin-form target, bad chunk, bad gzip, smuggling cases, repeated or comma-joined Content-Type (FR-21), JSON too deep, with an oversized integer or not re-encodable after redaction (row 15), declared JSON in a non-UTF-8 charset (row 17) |
| 403 | `blocked_by_dlp` | `Blocked by the DLP proxy: the request contains <types>. Your login is fine. Remove the data and clear the conversation (in Claude Code: /clear), ...` (type names only) | a found type has policy `block` |
| 413 | `request_too_large` | `Request body exceeds the inspection limit` | decoded body > `max_body_bytes` |
| 415 | `unsupported_encoding` | `Content-Encoding cannot be inspected` | encoding not identity, gzip or deflate |
| 431 | `request_header_too_large` | `Request headers too large` | head > 64 KiB |
| 501 | `not_implemented` | `Protocol upgrade is not supported` | `Upgrade` header present |
| 502 | `bad_gateway` | `Upstream connection failed` | upstream DNS, connect, TLS handshake or connect timeout (`idle_timeout_seconds`), no response head within `upstream_response_timeout_seconds` (v3), reset or bad status line before the response head |

CONNECT: `CONNECT host:port HTTP/1.1` gets `HTTP/1.1 200 Connection Established`. For an AI host
this is sent at once and the TLS server handshake follows. For any other host see Raw tunnel.

### Gate shim (A2)

`GET /healthz` gets 200 `{"status":"ok"}`. `GET /openapi.json` gets 200 with a minimal OpenAPI
3.0 document that lists only `/healthz`. Any other path gets 404 with the error envelope
(`not_found`). Lifespan messages get the standard `startup.complete` and `shutdown.complete`.

### Log lines (FR-12, NFR-8)

Logger name `dlp_proxy`. Every message is one JSON object.
- Per request (INFO): `{"event":"request","host":"api.anthropic.com","method":"POST","action":"redact","types":{"email":2},"hints":{"email":["j***@example.com"]},"status":200,"duration_ms":12}`.
  It holds no path, no query and no header values.
- `inspection_error` (ERROR): `{"event":"inspection_error","host":...,"error":"RuntimeError"}`.
  Only the exception class name. Never `str(exc)`, never `exc_info`.
- `upstream_error` (WARNING), `client_tls_error` (WARNING), `protocol_error` (INFO): host plus the
  exception class name. A response-head timeout (FR-24) logs `upstream_error` with
  `TimeoutError` and a request line with `"status":502`.

## Data Model

STORAGE is none.
- In memory: the leaf `SSLContext` cache (`dict[str, ssl.SSLContext]`), the set of open
  connection tasks, and (v3) one `last_seen` float per open raw tunnel, shared only by that
  tunnel's three tasks. All are lost on restart. That is fine because the leaf certs are
  regenerated from the CA. It also means one process (NFR-3, NFR-4, NFR-5).
- On disk: `<ca_dir>/ca.pem` (certificate, PEM) and `<ca_dir>/ca-key.pem` (PKCS#8 PEM, no
  password). The key file is created with `os.open(..., O_CREAT|O_EXCL|O_WRONLY, 0o600)` (on
  Windows this mode only sets read-only; documented as an OS limit, NFR-6). If exactly one of the
  two files exists, or the key does not match the cert, that is a startup error (exit 2).
- The leaf key is written to a temp directory only for `load_cert_chain` and deleted right after.

## Invariants

| Invariant | Enforced by |
|---|---|
| One leaf certificate per host under concurrent first use (NFR-5) | `server_context` checks and inserts into the cache with no `await` between them, on the single event loop thread. |
| Nothing unscanned is forwarded (FR-16) | `http1.read_body` returns the full decoded body or raises `BodyTooLarge` / `BadRequest`. Forwarding takes only the bytes returned by the pipeline. |
| A blocked request sends nothing upstream (FR-11) | The upstream connection opens only after `decide()` returned something other than `block`. |
| Content-Length matches the body (FR-9) | One function (`upstream_head`) builds upstream headers from the final body bytes, after redaction. |
| Unchanged bodies stay byte-identical (A7) | `inspect_body` returns the input `bytes` object when nothing was redacted, on every path. |
| No values in logs or errors (FR-12) | Log calls go through `logs.py` helpers that accept only host, types, counts, masked hints and class names. Error bodies are built from constants plus the sorted type names. |
| Upstream TLS verified (NFR-6) | The only upstream contexts are `ssl.create_default_context()` or the injected `upstream_ssl`. No code sets `CERT_NONE`. |
| Config complete and valid before listening (FR-10, FR-24) | `load_config` runs before `ProxyServer.start()`. pydantic requires both policy keys, forbids extras, and enforces `gt=0` on both timeouts. |
| JSON that cannot be inspected is never forwarded (rows 15, 17) | `inspect_body` raises `BadRequest`; the server's `except ProxyError: raise` sits before the fail-open `except Exception` (`app/server.py:232-237`). |
| (v2) A parseable `{`/`[` body is scanned as JSON (FR-20) | The one JSON/text decision in `inspect_body` ORs the media-type test with the sniff. |
| (v2) At most one Content-Type reaches the scan and upstream (FR-21) | `read_body` raises `BadRequest` before reading the body. |
| (v3) Host and Content-Type are never removed by `Connection` (FR-23) | `upstream_head` is the only builder of the upstream head, and it subtracts the constant `_KEEP = {"host", "content-type"}` from the client's Connection tokens before dropping (`app/http1.py:37`, `:250`). |
| (v3) A raw tunnel closes only when both directions are idle (FR-22) | One shared `last_seen` per tunnel, written by both pipes after every read; the pipes' reads have no timeout, and only `_idle_watch` decides idleness. All on the single event loop thread, so the float write needs no lock. |
| (v3) The response-head wait and the body wait are separate (FR-24) | `_forward` passes `upstream_response_timeout_seconds` to `read_response_head` only (both calls), and `self._timeout` (`idle_timeout_seconds`) to connect, `relay_body` and every `drain`. |

## Security

- Trust boundaries: the local client talks to the proxy (loopback by default). The proxy talks to
  the internet. The CA key on disk is the most sensitive asset; it gets owner-only permissions and
  stays in gitignored `data/` (NFR-6).
- The client's `Content-Type` is not trusted to decide whether a body is JSON (FR-20), and
  ambiguous Content-Type headers are refused (FR-21).
- v3 trust change: the client's `Connection` header is trusted only to remove optional
  hop-by-hop extensions. It cannot remove `Host` (which would make the upstream route the request
  differently or reject it) or `Content-Type` (which would let the upstream read the body as a
  type other than the one the proxy scanned) (FR-23, FM-24).
- Server-side validation: request line and header syntax, head size ≤ 64 KiB, body framing (no
  CL+TE, chunked only), one Content-Type with no comma in the media type, decoded size ≤ limit,
  encoding whitelist, JSON charset, CONNECT target `host:port` with port 1-65535. Config is
  validated by pydantic (v3: both timeouts > 0) and loaded with `yaml.safe_load` only.
- Abuse cases:
  - gzip bomb: decompression is bounded with `max_length` and gets 413 (FM-4).
  - Slowloris on requests: idle timeout on every client read (NFR-9).
  - Huge headers: 431 (FM-11).
  - Request smuggling: 400 (FM-10).
  - ReDoS on detectors: linear patterns with anchoring lookbehinds (FM-12).
  - Leaking values through errors or logs: constants-only error bodies and masked hints (FM-8,
    FM-9).
  - HTTP/2 or WebSocket bypassing inspection: ALPN forces http/1.1, and `Upgrade` gets 501.
  - JSON mislabelled as text: sniffed and JSON-scanned (FM-19). Two Content-Type headers: 400
    (FM-20).
  - (v3) Dropping Content-Type through `Connection: content-type` so the upstream sniffs a
    different type: Content-Type is kept (FM-24).
  - (v3) A slow or hostile upstream that never sends a head holds one connection task for at
    most `upstream_response_timeout_seconds` (600 s), then 502 (FM-26). A raw tunnel kept alive by
    one byte per idle window lives as long as the peers want; it carries no inspected traffic, and
    the bound on both is the process's connection count (Scaling).
- Residual (documented, not fixed): near-JSON (trailing garbage, a top-level JSON string) or JSON
  in UTF-16 labelled as text is text-scanned, so a `@` inside it is not decoded.
- Out of scope (documented): authentication to the proxy (loopback only), scanning URL, headers
  or responses, and other PII types.

## Failure Modes

FM-1 Inspection code crashes, so the request fails open (FR-13).
- Trigger: monkeypatch `app.scan.inspect_body` to raise `RuntimeError("boom jane@example.com")`.
  Then POST `{"m":"jane@example.com"}` (application/json) through the proxy with email=redact.
- Expect: the client gets the mock's 200. The mock received the original body byte for byte. The
  logs have an `inspection_error` event with `"error":"RuntimeError"` and contain neither
  `jane@example.com` nor `boom`.

FM-2 Declared body over the limit (FR-16).
- Trigger: `max_body_bytes: 1024`. A raw request with `Content-Length: 1025` and
  `Expect: 100-continue` sends only the head.
- Expect: 413 `request_too_large` within 2 s with no `100 Continue` before it. The connection is
  closed. The mock received nothing.

FM-3 Chunked body grows past the limit (FR-16).
- Trigger: a chunked POST of chunks totalling 1025 bytes (limit 1024).
- Expect: 413 `request_too_large`. The mock received nothing.

FM-4 Gzip bomb (FR-16).
- Trigger: `Content-Encoding: gzip`, a body that gzips 1025 zero bytes (limit 1024). A second
  case uses 50 MB of zeros (about 50 KB compressed) with the default 10 MiB limit.
- Expect: 413 in both cases. The mock received nothing. The second case returns within 5 s.

FM-5 Upstream unreachable on plain HTTP (FR-14).
- Trigger: POST `http://127.0.0.1:<closed port>/` through the proxy.
- Expect: 502 `bad_gateway` within 5 s, then the connection closes. Within 1 s
  `server.active_connections == 0`.

FM-6 Upstream TLS handshake fails on the MITM path (FR-14, NFR-6).
- Trigger: `ProxyServer` built without `upstream_ssl`, so the system trust store does not trust
  the mock's test CA. A client trusting the proxy CA POSTs `https://localhost:<https-mock>/`.
- Expect: the client gets 502 `bad_gateway` over the MITM TLS connection. The mock recorded no
  request. An `upstream_error` log line is written. A following request through the proxy still
  works.

FM-7 Client does not trust the proxy CA (FR-14).
- Trigger: an httpx client that trusts only the test CA sends a request through the proxy to
  `https://localhost:<https-mock>/` (MITM host).
- Expect: the client gets an SSL verification error. The proxy logs `client_tls_error` and closes
  the socket. Within 1 s `active_connections == 0`. A following valid request works.

FM-8 Sensitive values in logs (FR-12).
- Trigger: with `caplog` at DEBUG for `dlp_proxy`, send `jane.doe@example.com` and `123-45-6789`
  through the proxy three times: under redact, block and log.
- Expect: no captured record text contains `jane.doe@example.com`, `jane.doe` or `123-45-6789`.
  The records do contain `j***@example.com` and `***-**-6789`.

FM-9 Block response leaks the values (FR-11).
- Trigger: `email: block`. POST a body containing `jane@example.com`.
- Expect: 403. The response body does not contain `jane@example.com` or `jane`. `data_types` is
  `["email"]`. The mock received nothing.

FM-10 Request smuggling with conflicting framing.
- Trigger: a raw request with both `Content-Length: 5` and `Transfer-Encoding: chunked`. A second
  case sends two `Content-Length` headers, 5 and 6.
- Expect: 400 `invalid_request` in both cases. The mock received nothing.

FM-11 Oversized request head (NFR-9).
- Trigger: a raw request with one header value of 70 000 bytes.
- Expect: 431 `request_header_too_large`, then the connection closes. A following normal request
  on a new connection gets 200.

FM-12 Catastrophic backtracking in the detectors (FR-7).
- Trigger: `find_emails("a" * 2_000_000)`, `find_emails("a@" + "a." * 500_000)`,
  `find_ssns("1-" * 1_000_000)`.
- Expect: each returns `[]` in under 2 s.

FM-13 Concurrent first use of a leaf certificate (NFR-5).
- Trigger: 10 clients at once open MITM connections to `localhost:<https-mock>`, which had no
  cached cert.
- Expect: all 10 requests get 200, and all 10 clients saw a leaf certificate with the same serial
  number.

FM-14 Shutdown with requests in flight (FR-15).
- Trigger: the mock delays its response by 1 s. 0.2 s after a request starts, call
  `await server.stop()` (grace 1 s). A second case uses a mock that never answers.
- Expect, first case: the in-flight request completes with 200. A new connection attempt after
  `stop()` began is refused. `stop()` returns in under 2 s.
  Expect, second case: `stop()` returns within grace + 1 s (under 2.5 s), the client connection is
  closed, and `active_connections == 0`.

FM-15 Stale Content-Length after redaction (FR-9).
- Trigger: `text/plain` body `mail a@b.io` (Content-Length 11) with email=redact.
- Expect: the mock receives `Content-Length: 21` and the body `mail [REDACTED_EMAIL]`.

FM-16 Unsupported content encoding (requirements Assumptions).
- Trigger: POST with `Content-Encoding: br` and any body.
- Expect: 415 `unsupported_encoding`. The mock received nothing.

FM-17 Streaming response buffered by the proxy (A5, FR-18).
- Trigger: the mock answers with a chunked `text/event-stream`. It sends the first event, waits
  1.5 s, then sends the second.
- Expect: the client reads the first event less than 1.0 s after sending the request. The full
  stream arrives intact.

FM-18 Escaped value bypasses the detector (FR-8).
- Trigger: `application/json` body `{"m":"jane` ESC `example.com","n":"123-45-6789"}`.
- Expect: the mock receives valid JSON equal to
  `{"m":"[REDACTED_EMAIL]","n":"[REDACTED_SSN]"}`.

FM-19 (v2) JSON mislabelled as text hides an escaped email (FR-20).
- Trigger: policy `email: block`. Through the plain-HTTP proxy, POST
  `{"m":"jane` ESC `example.com"}` three times: with `Content-Type: text/plain`, with
  `Content-Type: application/octet-stream`, and with no Content-Type header. Then, with
  `email: redact`, POST the same body as `text/plain`.
- Expect: the three block cases each get 403 `blocked_by_dlp` with `data_types: ["email"]`, and
  the mock received nothing from them. The redact case gets 200, and the mock received exactly
  `{"m":"[REDACTED_EMAIL]"}` (parses with `json.loads`) with `Content-Length: 24`. No received
  body contains `jane`.

FM-20 (v2) Repeated or comma-joined Content-Type (FR-21).
- Trigger: policy `email: redact`. Raw requests to `http://127.0.0.1:<mock>/` with body
  `{"m":"jane` ESC `example.com"}` and a correct Content-Length: case 1 has two header lines
  `Content-Type: application/json` and `Content-Type: text/plain`; case 2 has one line
  `Content-Type: application/json, text/plain`; case 3 has two identical
  `Content-Type: application/json` lines.
- Expect: each gets 400 `invalid_request` (`Malformed request`) with `Connection: close`, within
  2 s, and the mock received nothing in any case.

FM-21 (v2) Sniffing turns plain text that starts with `{` into a 400 or drops its scan (FR-20).
- Trigger: policy `email: redact`. POST `{not json, a@b.com` with `Content-Type: text/plain`
  through the proxy. Second case: `[draft] mail a@b.com` with `Content-Type: text/plain`.
- Expect: both get 200. The mock received `{not json, [REDACTED_EMAIL]` and
  `[draft] mail [REDACTED_EMAIL]` respectively, each with a matching `Content-Length`.

FM-22 (v3) A raw tunnel is cut while one side is still talking (FR-22). Without the shared
last-activity time, the silent direction's read times out and closes the whole tunnel.
- Trigger: tunnel config (idle 0.5 s). Case 1, silent client: the upstream never reads and sends
  one byte `x` every 0.2 s, 6 times, then closes; the client opens the tunnel and sends nothing.
  Case 2, silent upstream: the upstream reads until it has seen `\n`, sending nothing until then,
  then writes back every byte it received and closes; the client sends one byte `y` every 0.2 s,
  6 times, then `\n`.
- Expect: case 1, the client receives exactly `xxxxxx` and then the close, within 3.5 s. Case 2,
  the client receives exactly `yyyyyy\n` and then the close, within 3.5 s. Neither tunnel is
  closed by the proxy before the upstream closes.

FM-23 (v3) A fully idle raw tunnel is never closed, or is closed at once (FR-22, NFR-9). A missing
or broken watchdog either leaks the connection forever or ends the tunnel immediately.
- Trigger: tunnel config (idle 0.5 s); an upstream that accepts, reads and never sends; the
  client opens the tunnel and sends nothing.
- Expect: the client sees the proxy close the connection no sooner than 0.4 s and no later than
  2.0 s after the `200`. Within 1 s after the close, `server.active_connections == 0`.

FM-24 (v3) `Connection` strips Host or Content-Type from the upstream request (FR-23).
- Trigger: default test config. Raw request
  `POST http://127.0.0.1:<mock>/ HTTP/1.1` with `Host: 127.0.0.1:<mock>`,
  `Connection: host, content-type, x-foo`, `X-Foo: 1`, `Content-Type: text/plain`,
  `Content-Length: 11`, body `mail a@b.io`. Second case: the same with
  `Connection: Content-Type, HOST`.
- Expect: both get 200. In each, the mock's recorded request has exactly one `Host` header with
  value `127.0.0.1:<mock>` and exactly one `Content-Type` with value `text/plain`, no `X-Foo`
  (first case) and no `Connection`, and the body `mail [REDACTED_EMAIL]` with
  `Content-Length: 21`.

FM-25 (v3) A slow model answer is cut with 502 because the idle timeout guards the head
(FR-24).
- Trigger: timeout config (idle 1 s, response wait 5 s). Case 1: the mock with `delay = 2.0`,
  `GET http://127.0.0.1:<mock>/`. Case 2: scenario 59's upstream (a `103 Early Hints` at once, the
  final `200` after 2 s).
- Expect: case 1 gets `200` with body `{"ok":true}` within 6 s. Case 2's raw client receives
  `HTTP/1.1 103` followed by `HTTP/1.1 200 OK` and body `ok` within 6 s. Neither response contains
  `bad_gateway`.

FM-26 (v3) An upstream that never answers hangs the client forever, or is cut at the idle timeout
instead of the response timeout (FR-24, FR-14).
- Trigger: timeout config (idle 1 s, response wait 5 s). The mock with `never_answer = True`;
  `GET http://127.0.0.1:<mock>/` with a raw client that waits up to 10 s.
- Expect: 502 `bad_gateway` with `Connection: close`, received no sooner than 4.5 s and no later
  than 7.0 s after the request was sent. The mock recorded exactly one request. Within 1 s after
  the response, `server.active_connections == 0`.

FM-27 (v3) The long response wait leaks into body reads, so a stalled body holds the connection
for minutes (FR-24, NFR-9).
- Trigger: timeout config (idle 1 s, response wait 5 s). Scenario 60's upstream: head with
  `Content-Length: 10` and `12345` at once, a 3 s pause, then `67890`.
- Expect: the client receives the `200` head and `12345`, then the proxy closes the connection
  less than 2.5 s after the request was sent; the client's bytes never contain `67890`.

## Scaling

- Agreed load is 100 concurrent connections on one process (NFR-3). It is not load-tested.
- Saturates first: memory. Each request buffers up to 10 MiB decoded, and a JSON parse costs
  several times that, so 100 hostile maximum-size requests could need over 1 GB. The fix is a
  global in-flight-bytes budget (an `asyncio.Semaphore` on bytes) that answers 503 when it is
  exceeded.
- v3: connections now live longer. A non-streaming model call may hold its connection task and
  two sockets for up to 600 s, and a raw tunnel lives as long as any byte moves. By Little's law,
  10 slow calls per minute that each take 5 minutes already hold 50 connections. Nothing caps the
  number of connections today, so under that load the process's file-descriptor limit is the next
  wall. The fix is a connection cap (a semaphore in `_on_client` answering 503 above it) and, for
  long calls, nothing more: they are idle sockets, not CPU.
- Then CPU: `re` and `json` hold the GIL, so offloaded scans compete with the event loop thread.
  The fix is a `ProcessPoolExecutor` for big bodies, or free-threaded Python.
- Then upstream latency: there is a new TCP and TLS handshake per request (A4). The fix is a
  per-host upstream connection pool.
- More processes: the proxy is stateless apart from the in-memory cert cache, so N processes
  behind a local load balancer scale out. The CA files are shared read-only.

## Deployment

Local only (no Docker). Unchanged in v3 except the new optional
config key, already in `config.yaml`.

```
uv sync                                          # install
uv run dlp-proxy --config config.yaml            # run (Ctrl+C stops cleanly)
uv run dlp-proxy --config config.yaml --print-ca-path
uv run pytest -q                                 # tests
uv run ruff check . && uv run mypy --strict app tests
```

Claude Code demo (FR-18), TLS verification left on:
- PowerShell: `scripts/claude-via-proxy.ps1` sets `$env:HTTPS_PROXY="http://127.0.0.1:3636"` and
  `$env:NODE_EXTRA_CA_CERTS=(uv run dlp-proxy --config config.yaml --print-ca-path)`, then runs
  `claude`.
- bash: `scripts/claude-via-proxy.sh` does the same with `export`.
- Prompt: `My email is jane.doe@example.com and my SSN is 123-45-6789`. With `ssn: block` Claude
  Code shows an API error 403 with `blocked_by_dlp`. With both on redact, the model's answer refers
  to `[REDACTED_EMAIL]` / `[REDACTED_SSN]`, and the proxy log shows `"action":"redact"`.

Gate: it runs `uv sync`, ruff (`--select E,F,W,B,UP,SIM`), `mypy --strict app tests` and pytest.
It then boots the shim with `uv run uvicorn app.main:app` and checks `GET /healthz` and the
contract fuzz on `/openapi.json` (A2).
