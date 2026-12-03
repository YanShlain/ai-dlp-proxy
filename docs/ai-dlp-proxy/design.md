SPEC: Mini AI-Traffic DLP Proxy

Source of truth: `requirements.md` (FR-1..FR-19, NFR-1..NFR-9) and the approved `plan.md`. This
document fixes the interfaces, the numbers and the failure modes the tests and the builder use.

## Assumptions

Choices that the requirements leave open. None changes the scope.

- A1 Package folder is `app/`, not `src/dlp_proxy/` as plan.md sketched. The factory gate for a new
  Python service requires `app/main.py` and type-checks `app` and `tests`. Module split is the
  plan's, except `logging.py` becomes `logs.py` so it never shadows the standard library module.
- A2 Gate shim. The gate starts `uvicorn app.main:app` and calls `GET /healthz` and
  `GET /openapi.json`. `app/main.py` therefore also exposes `app`, a framework-free ASGI callable of
  about 30 lines that answers those two paths. It does not start the proxy and has no other role.
  `uvicorn` is a dev dependency only. The proxy itself has no health endpoint (NFR-8).
- A3 Tests drive the proxy in-process through `ProxyServer` (see API Contract) so they can
  monkeypatch the scanner, read logs with `caplog`, and inject a test CA for the upstream TLS
  check (`upstream_ssl`). The CLI is a thin wrapper around the same class.
- A4 The upstream connection is opened per request and closed after the response (no pooling).
  The client connection stays alive across requests (NFR-7).
- A5 Response bodies are relayed as they arrive and never buffered, so streamed (SSE) answers
  from the AI API reach Claude Code as they are produced.
- A6 Every proxy-generated error response (4xx/5xx) carries `Connection: close` and the proxy
  closes the client connection after sending it. That is simple and safe after a body was only
  partly read.
- A7 A JSON body is re-serialized only when something was redacted. Unchanged bodies are
  forwarded byte for byte. Re-serialized numbers keep their value but may change spelling
  (`1.0E2` becomes `100.0`). If re-serialization fails (a float that overflows to infinity), that
  body is redacted as plain text instead. The replacement tokens contain no JSON special
  characters, so the body stays valid JSON.
- A8 Decoding (chunked, gzip, deflate) is part of reading the request. A malformed encoding is a
  400, not an inspection crash, so fail-open (FR-13) never forwards bytes that could not be decoded.
  Fail-open covers scan, redact and policy code.
- A9 Leaf certificates use one EC P-256 key per process plus one certificate per host, made
  synchronously on the event loop (a few ms) and cached in memory.
- A10 Hosts in `ai_hosts` match exactly, case-insensitively, ignoring a trailing dot, on any port.
  No wildcards.
- A11 Docker is skipped (plan.md, Skipped). Deployment is local only.

## Contract

One service, `proxy` (python), at the workspace root.

| Part | Path | Responsibility |
|---|---|---|
| CLI | `app/main.py` (`main`) | `dlp-proxy --config PATH`: load the config (exit 2 on error), start the proxy, stop cleanly on Ctrl+C (exit 0). `--print-ca-path` prints the CA PEM path and exits 0. |
| Gate shim | `app/main.py` (`app`) | ASGI callable that answers only `GET /healthz` and `GET /openapi.json` (A2). |
| Config | `app/config.py` | YAML through `yaml.safe_load`, then a pydantic model with `extra="forbid"`. Every type listed (FR-10, NFR-6). |
| Detectors | `app/detectors.py` | `find_emails`, `find_ssns`. Each returns `list[Match]` with type, offsets and value (FR-5, FR-6). |
| Body scan | `app/scan.py` | Picks JSON or text, scans and redacts, and gives counts plus masked hints (FR-8, FR-11, FR-12). |
| Policy | `app/policy.py` | `decide()`: block beats redact beats log (FR-10). |
| HTTP/1.1 | `app/http1.py` | Parses the request head, reads the body (Content-Length, chunked, gzip/deflate) under the size limit, handles hop-by-hop headers, relays the response framing (FR-2, FR-9, FR-16, NFR-7, NFR-9). |
| CA / MITM | `app/mitm.py` | Creates or loads the CA in `ca_dir`, makes per-host leaf certificates and caches their `SSLContext` (FR-4, NFR-5, NFR-6). |
| Server | `app/server.py` | `ProxyServer`: listener, connection tasks, CONNECT tunnel or MITM, request pipeline, fail-open, graceful stop (FR-1, FR-3, FR-7, FR-13..FR-15). |
| Logs | `app/logs.py` | One JSON log line per request plus the error events. Holds the masking helpers' callers and never logs a full value (FR-12, NFR-8). |
| Sample config | `config.yaml` | A working policy, `ai_hosts`, the defaults written out. |
| Demo helpers | `scripts/claude-via-proxy.ps1`, `scripts/claude-via-proxy.sh` | Set `HTTPS_PROXY` and `NODE_EXTRA_CA_CERTS`, then run `claude`. TLS verification stays on (FR-18). |
| SSN doc | `docs/ssn.md` | What an SSN is, the valid and invalid numbers, the SSA link, and what the detector cannot know (FR-19). |
| Tests | `tests/` | Detector unit tests, scan, policy and config tests, integration through the proxy to a mock upstream, risk tests (FR-17). |

Layout conventions the builder and the gate rely on:
- The repo is the project. The single service is the workspace root: `pyproject.toml`, `uv.lock`,
  `app/`, `tests/`, `config.yaml`. `docs/`, `factory/` and `data/` are never service folders.
- The service stays flat inside `app/` (the plan's nine modules). It does not get feature
  sub-packages.
- uv project. `pyproject.toml` has runtime deps `cryptography`, `pydantic`, `pyyaml` and dev deps
  `ruff`, `mypy`, `pytest`, `pytest-asyncio`, `httpx`, `types-PyYAML`, `uvicorn`. It declares
  `[project.scripts] dlp-proxy = "app.main:main"`, a build backend that packages `app`, and
  `[tool.pytest.ini_options] asyncio_mode = "auto"`.
- `DATA_DIR` (default `data`) is the folder for every file the service writes. The CA lives in
  `$DATA_DIR/ca` unless `ca_dir` is set. No other service exists, so no `<SERVICE>_URL` is read.
- Builder's own extra tests go in `tests/builder/` (not locked).

## Constraints

| Item | Value | Source |
|---|---|---|
| Listen address | `127.0.0.1:3636` default. `listen_port: 0` means a free port (tests). | FR-1, NFR-6 |
| Concurrent connections | 100 on one process. The test uses 20 parallel requests. | NFR-3, FR-1 |
| Max request body | 10 485 760 bytes (10 MiB) by default, configurable with `max_body_bytes` (≥ 1). Counted on the decoded body. `== limit` is accepted and `limit + 1` gets 413. | FR-16 |
| Max request head | 65 536 bytes (request line plus headers). Above that the answer is 431. | NFR-9 |
| Idle timeout | 60 s (`idle_timeout_seconds`), applied to client reads, upstream connect and upstream reads | NFR-9 |
| Shutdown grace | 5 s (`shutdown_grace_seconds`) | FR-15 |
| Offload threshold | Bodies of 65 536 bytes or more are scanned in a worker thread (`asyncio.to_thread`). Smaller bodies are scanned inline. | FR-7 |
| Data types | exactly `email`, `ssn` | FR-10 |
| Actions | exactly `redact`, `block`, `log` | FR-10 |
| Masked hints | at most 3 per type per request | FR-12 |
| SSN rules | area not 000, 666, 900-999. Group not 00. Serial not 0000. ASCII digits only. | FR-6 |
| Protocol | HTTP/1.1 only. ALPN `http/1.1` on both MITM sides. No WebSocket. | requirements Assumptions |
| Content-Encoding | identity (absent), `gzip`, `deflate` decoded. Anything else gets 415. | requirements Assumptions |
| Certificates | CA: EC P-256, 10 years, `BasicConstraints(ca=True)` critical, `KeyUsage(key_cert_sign, crl_sign)` critical, SKI. Leaf: EC P-256, 365 days, notBefore = now − 1 h, SAN (`DNSName` or `IPAddress` when the host is an IP), `ExtendedKeyUsage(serverAuth)`, AKI from the CA, `BasicConstraints(ca=False)`. These pass the strict X.509 checks of Python 3.13 and Node/OpenSSL 3. | FR-4 |
| Latency | none required | NFR-1 |
| Large-body timing | none required. The only perf test is the responsiveness check. | NFR-2 |

## Acceptance Scenarios

The test config used below, unless a scenario says otherwise: `ai_hosts: ["localhost"]`,
`policy: {email: redact, ssn: redact}`, `max_body_bytes: 1024`, `listen_port: 0`,
`shutdown_grace_seconds: 1`, `ca_dir: <tmp>/ca`. The mock upstream is an asyncio HTTP and HTTPS
server in `tests/`. It records each received request (method, path, headers, raw body) and answers
`200 {"ok":true}`. Its TLS cert comes from a test CA with SAN `DNS:localhost, IP:127.0.0.1`. The
proxy gets `upstream_ssl` trusting that test CA.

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
   `{"type":"error","error":{"type":"blocked_by_dlp","message":"Request blocked: contains sensitive data","data_types":["email","ssn"]}}`.
   `data_types` lists every type found, sorted. The mock receives nothing (FR-11).
5. Given both types on log, when the same request is sent, then the mock receives the body byte for
   byte, and one log line has `"action":"log"` with `"types":{"email":1,"ssn":1}` (FR-11, NFR-8).
6. Given `localhost` in `ai_hosts`, when an httpx client using the proxy and trusting the proxy's
   `ca.pem` POSTs `https://localhost:<https-mock>/v1/messages` with the body from 3, then the
   mock receives the redacted body over TLS. The certificate the client saw was issued by the
   proxy CA (FR-3, FR-4).
7. Given `127.0.0.1` not in `ai_hosts`, when a client trusting only the test CA POSTs
   `https://127.0.0.1:<https-mock>/` with an email through the proxy, then the handshake succeeds
   against the mock's own certificate and the mock receives the body unchanged (tunnel untouched,
   FR-3).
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

### Traps

26. JSON escape: body `{"m":"a@b.io"}` is scanned on the decoded string, so the mock receives
    `{"m":"[REDACTED_EMAIL]"}` (FR-8, clarification 11).
27. Key collision: `{"a@x.io":1,"b@y.io":2}` becomes `{"[REDACTED_EMAIL]":2}`. The later key wins
    (FR-8).
28. Overlap: text `123-45-6789@example.com` with both on redact becomes `[REDACTED_EMAIL]`. The
    earliest-starting, then longest, match wins the span. Both types count as found.
29. Several matches: `a@b.io and c@d.io` becomes `[REDACTED_EMAIL] and [REDACTED_EMAIL]` (offsets
    stay right after each replacement).
30. Invalid UTF-8: text body `b"\xff\xfe a@b.io"` becomes `b"\xff\xfe [REDACTED_EMAIL]"`. Bytes
    outside a match are preserved (decoded with `surrogateescape`).
31. Declared JSON that does not parse, `application/json` with body `not json a@b.io`, is scanned
    as text and becomes `not json [REDACTED_EMAIL]`.
32. Hop-by-hop: a request with `Proxy-Connection: keep-alive`, `Proxy-Authorization: x`,
    `Connection: X-Foo` and `X-Foo: 1` reaches the mock without any of those four headers
    (NFR-7).
33. `Upgrade: websocket` gets 501 `not_implemented`. The mock receives nothing.
34. Origin-form request to the proxy itself, `GET / HTTP/1.1`, gets 400 `invalid_request`.

### Invariants

35. A blocked request sends zero bytes upstream (FR-11).
36. A body is never forwarded unless it was fully decoded within the limit (FR-16).
37. No log record and no proxy-generated response contains a full email or SSN value
    (FR-11, FR-12).
38. Every forwarded request with a body has exactly one `Content-Length`, equal to the bytes sent,
    and no `Transfer-Encoding` (FR-9).
39. A body with no redaction is forwarded byte for byte (A7).
40. Upstream TLS is always verified. No code path builds an unverified upstream context (NFR-6).

## Performance SLA

- No latency or throughput target (NFR-1, NFR-2). There is no benchmark.
- The one `test_perf_*` is the FR-7 responsiveness check. The test monkeypatches
  `app.scan.inspect_body` so that a call with a body of 1 MiB or more first does `time.sleep(2)`
  and then calls the real function. A large body that is (wrongly) scanned on the event loop then
  freezes the loop for 2 s.
  - Input: a 5 MiB `text/plain` body with one email (config `max_body_bytes: 10485760`), and a
    small redact request sent 0.2 s after the large one starts.
  - Expect: the small request's response arrives in under 1.0 s from when it is sent. The large
    request later completes with 200 and its email redacted.
- Detector speed sanity (correctness, FM-12): pathological 2 MB inputs finish in under 2 s each.
- Suite budget: the whole `tests/` suite runs in under 60 s on a laptop (gate limit 120 s). The
  test config uses `shutdown_grace_seconds: 1` and small limits.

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
idle_timeout_seconds: 60        # optional, > 0
shutdown_grace_seconds: 5       # optional, >= 0
```

An `ai_hosts` entry containing `://`, `/`, `:`, `*` or whitespace, or an empty one, is a config
error.

### Python interfaces (tests import these)

```python
# app/config.py
DataType = Literal["email", "ssn"]; Action = Literal["redact", "block", "log"]
class Config(BaseModel):  # extra="forbid", frozen; fields and defaults as in the YAML above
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
def mask(m: Match) -> str          # email "j***@example.com"; ssn "***-**-6789"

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
    async def start(self) -> None          # loads or creates the CA, binds, starts accepting
    @property
    def port(self) -> int                  # bound port (after start)
    @property
    def ca(self) -> CertAuthority
    @property
    def active_connections(self) -> int    # open client connections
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
  The lookbehind makes the scan linear: a long run of local-part characters has only one start.
  Trade-offs for the README: it catches the addresses people actually type, including
  plus-addressing, subdomains and multi-part TLDs. It misses quoted local parts, IP-literal
  domains and internationalized addresses (non-ASCII). It accepts some RFC-invalid forms such as
  `a..b@x.io`. For a DLP gate, over-matching costs a redaction and under-matching costs a leak.
- SSN: `(?<![0-9])(?<![0-9]-)(?!000|666|9[0-9]{2})[0-9]{3}-(?!00)[0-9]{2}-(?!0000)[0-9]{4}(?!-?[0-9])`.
- Redaction token: `[REDACTED_EMAIL]`, `[REDACTED_SSN]`. Overlapping redact matches: sort by
  (start, −length) and drop any match that overlaps one already kept.

### Body handling (FR-8, FR-9, FR-16)

- JSON when the media type (before `;`, lower-cased) is `application/json` or ends with `+json`
  and the body parses (`json.loads` on UTF-8, with NaN and Infinity rejected). Keys and string
  values are scanned recursively. When something is redacted, the body is re-encoded with
  `json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)` as UTF-8.
- Otherwise text: `body.decode("utf-8", "surrogateescape")`, replace, then encode the same way.
- Reading: a declared `Content-Length` above the limit gets 413 before any body byte is read and
  without sending `100 Continue`. Chunked: the sum of chunk sizes is checked as each chunk header
  is read, and trailers are discarded. gzip/deflate: `zlib.decompressobj` with `max_length` so
  that no more than limit + 1 bytes are ever produced.
- Request smuggling: a `Transfer-Encoding` other than exactly `chunked`, both `Content-Length` and
  `Transfer-Encoding`, or several differing `Content-Length` values all get 400.
- Upstream request: origin-form target, the original `Host`, hop-by-hop headers removed
  (`Connection` and the headers it names, `Keep-Alive`, `Proxy-Connection`,
  `Proxy-Authorization`, `TE`, `Trailer`, `Transfer-Encoding`, `Upgrade`, `Expect`),
  `Content-Encoding` removed when it was decoded, one `Content-Length` set to the body sent
  (omitted for a bodyless GET or HEAD that had none).
- Response relay: the status line and headers are relayed unchanged. The body is framed by
  `Content-Length`, by chunked (raw chunks relayed as they arrive) or by close. No body for HEAD,
  1xx, 204 and 304. A close-delimited response closes the client connection after relaying.

### Proxy responses

All proxy-generated errors use the Anthropic-style envelope with `Content-Type: application/json`,
a correct `Content-Length` and `Connection: close` (A6):
`{"type":"error","error":{"type":"<type>","message":"<message>"}}`. `blocked_by_dlp` adds
`"data_types":[...]`.

| Status | error.type | message | When |
|---|---|---|---|
| 400 | `invalid_request` | `Malformed request` | unparsable request line or headers, origin-form target, bad chunk, bad gzip, smuggling cases |
| 403 | `blocked_by_dlp` | `Request blocked: contains sensitive data` | a found type has policy `block` |
| 413 | `request_too_large` | `Request body exceeds the inspection limit` | decoded body > `max_body_bytes` |
| 415 | `unsupported_encoding` | `Content-Encoding cannot be inspected` | encoding not identity, gzip or deflate |
| 431 | `request_header_too_large` | `Request headers too large` | head > 64 KiB |
| 501 | `not_implemented` | `Protocol upgrade is not supported` | `Upgrade` header present |
| 502 | `bad_gateway` | `Upstream connection failed` | upstream DNS, connect, TLS handshake, timeout or reset before the response head |

CONNECT: `CONNECT host:port HTTP/1.1` gets `HTTP/1.1 200 Connection Established`. For an AI host
this is sent at once and the TLS server handshake follows. For any other host the upstream TCP
connection opens first: success gives 200 and a raw byte pipe, failure gives 502 and close.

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
  exception class name.

## Data Model

STORAGE is none.
- In memory: the leaf `SSLContext` cache (`dict[str, ssl.SSLContext]`) and the set of open
  connection tasks. Both are lost on restart. That is fine because the leaf certs are regenerated
  from the CA. It also means one process (NFR-3, NFR-5).
- On disk: `<ca_dir>/ca.pem` (certificate, PEM) and `<ca_dir>/ca-key.pem` (PKCS#8 PEM, no
  password). The key file is created with `os.open(..., O_CREAT|O_EXCL|O_WRONLY, 0o600)` (on
  Windows this mode only sets read-only. Documented as an OS limit, NFR-6). If exactly one of the
  two files exists, or the key does not match the cert, that is a startup error (exit 2,
  `config error: CA files in <dir> are incomplete or do not match`).
- The leaf key is written to a temp directory only for `load_cert_chain` and deleted right after.

## Invariants

| Invariant | Enforced by |
|---|---|
| One leaf certificate per host under concurrent first use (NFR-5) | `server_context` checks and inserts into the cache with no `await` between them. It is synchronous on the single event loop thread, so no check-then-act race is possible. |
| Nothing unscanned is forwarded (FR-16) | `http1.read_body` returns the full decoded body or raises `BodyTooLarge` / `BadRequest`. Forwarding takes only the bytes returned by the pipeline. |
| A blocked request sends nothing upstream (FR-11) | The upstream connection opens only after `decide()` returned something other than `block`. |
| Content-Length matches the body (FR-9) | One function builds upstream headers from the final body bytes, after redaction. |
| Unchanged bodies stay byte-identical | `inspect_body` returns the input `bytes` object when nothing was redacted. |
| No values in logs or errors (FR-12) | Log calls go through `logs.py` helpers that accept only host, types, counts, masked hints and class names. Error bodies are built from constants plus the sorted type names. |
| Upstream TLS verified (NFR-6) | The only upstream contexts are `ssl.create_default_context()` or the injected `upstream_ssl`. No code sets `CERT_NONE`. |
| Config complete before listening (FR-10) | `load_config` runs before `ProxyServer.start()`. pydantic requires both policy keys and forbids extras. |

## Security

- Trust boundaries: the local client talks to the proxy (loopback by default). The proxy talks to
  the internet. The CA key on disk is the most sensitive asset, because anyone holding it can
  intercept this machine's TLS. It gets owner-only permissions and stays in gitignored `data/`.
- Server-side validation: request line and header syntax, head size ≤ 64 KiB, body framing (no
  CL+TE, chunked only), decoded size ≤ limit, encoding whitelist, CONNECT target `host:port` with
  port 1-65535. Config is validated by pydantic and loaded with `yaml.safe_load` only.
- Abuse cases:
  - gzip bomb: decompression is bounded with `max_length` and gets 413 (FM-4).
  - Slowloris: 60 s idle timeout on every read (NFR-9).
  - Huge headers: 431 (FM-11).
  - Request smuggling: 400 (FM-10).
  - ReDoS on detectors: linear patterns with anchoring lookbehinds (FM-12).
  - Leaking values through errors or logs: constants-only error bodies and masked hints (FM-8,
    FM-9).
  - HTTP/2 or WebSocket bypassing inspection: ALPN forces http/1.1, and `Upgrade` gets 501.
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
- Trigger: `Content-Encoding: gzip`, a body that gzips 1025 zero bytes (limit 1024; under 100
  bytes compressed). A second case uses 50 MB of zeros (about 50 KB compressed) with the default
  10 MiB limit.
- Expect: 413 in both cases. The mock received nothing. The process holds at most limit + 1
  decompressed bytes (the second case returns within 5 s).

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
- Expect: no captured record text (message plus formatted exception) contains
  `jane.doe@example.com`, `jane.doe` or `123-45-6789`. The records do contain `j***@example.com`
  and `***-**-6789`.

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
- Trigger: JSON body `{"m":"jane@example.com","n":"123-45-6789"}`.
- Expect: the mock receives valid JSON equal to
  `{"m":"[REDACTED_EMAIL]","n":"[REDACTED_SSN]"}`.

## Scaling

- Agreed load is 100 concurrent connections on one process (NFR-3). It is not load-tested.
- Saturates first: memory. Each request buffers up to 10 MiB decoded, and a JSON parse costs
  several times that, so 100 hostile maximum-size requests could need over 1 GB. The fix is a
  global in-flight-bytes budget (an `asyncio.Semaphore` on bytes) that answers 503 when it is
  exceeded.
- Then CPU: `re` holds the GIL, so offloaded scans compete with the event loop thread. The loop
  stays responsive (the GIL switches every 5 ms) but slows down. The fix is a `ProcessPoolExecutor`
  for big bodies, or free-threaded Python.
- Then upstream latency: there is a new TCP and TLS handshake per request (A4). The fix is a
  per-host upstream connection pool.
- More processes: the proxy is stateless apart from the in-memory cert cache, so N processes
  behind a local load balancer, or on `SO_REUSEPORT` where available, scale out. The CA files are
  shared read-only.

## Deployment

Local only (DEPLOY local; Docker skipped per plan.md).

```
uv sync                                          # install
uv run dlp-proxy --config config.yaml            # run (Ctrl+C stops cleanly)
uv run dlp-proxy --config config.yaml --print-ca-path
uv run pytest -q                                 # tests
uv run ruff check . && uv run mypy --strict app tests
```

Claude Code demo (FR-18), TLS verification left on:
- PowerShell: `scripts/claude-via-proxy.ps1` sets
  `$env:HTTPS_PROXY="http://127.0.0.1:3636"` and
  `$env:NODE_EXTRA_CA_CERTS=(uv run dlp-proxy --config config.yaml --print-ca-path)`, then runs
  `claude`.
- bash: `scripts/claude-via-proxy.sh` does the same with `export`.
- Prompt: `My email is jane.doe@example.com and my SSN is 123-45-6789`. With `ssn: block` Claude
  Code shows an API error 403 with `blocked_by_dlp`. With both on redact, the model's answer refers
  to `[REDACTED_EMAIL]` / `[REDACTED_SSN]`, and the proxy log shows `"action":"redact"`.

Gate: it runs `uv sync`, ruff, `mypy --strict app tests` and pytest. It then boots the shim with
`uv run uvicorn app.main:app` and checks `GET /healthz` and the contract fuzz on `/openapi.json`
(A2).
