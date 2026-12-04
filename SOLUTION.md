# SOLUTION: Mini AI-Traffic DLP Proxy

A local HTTP/HTTPS proxy, in Python with asyncio, that intercepts traffic to AI services and
redacts, blocks or logs email addresses and US Social Security Numbers in request bodies before
they leave the machine.

- Code: `app/` (9 small modules, about 1,350 lines)
- Tests: `tests/`, 213 pytest tests (about 40 s)
- Full specification: [`docs/design.md`](docs/design.md). Code comments and test names cite its
  IDs (FR-n requirements, FM-n failure modes).
- SSN background: [`docs/ssn.md`](docs/ssn.md)

## 1. How to run it

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/). Claude Code only for the demo.

```
uv sync
uv run dlp-proxy --config config.yaml      # listens on 127.0.0.1:3636, Ctrl+C stops cleanly
```

Tests and checks:

```
uv run pytest -q
uv run ruff check .
uv run mypy --strict app tests
```

### Configuration (`config.yaml`)

```yaml
listen_host: 127.0.0.1
listen_port: 3636
ai_hosts: [api.anthropic.com, api.openai.com]   # MITM only these; tunnel everything else
policy:                                        # every type must be listed
  email: redact                                # redact | block | log
  ssn: block
max_body_bytes: 10485760                       # decoded size
on_oversize: pass                              # pass (default) | reject (413)
idle_timeout_seconds: 60
upstream_response_timeout_seconds: 600         # a model call can think for minutes
shutdown_grace_seconds: 5
```

An invalid config (a missing type, an unknown action or key) stops the proxy at startup with
exit code 2 and a `config error:` message. The proxy never runs with a partial policy.

### Trusting the CA

On first start the proxy creates a local CA in `data/ca/` (`ca.pem`, and `ca-key.pem` with
owner-only permissions where the OS supports it). Print the path with:

```
uv run dlp-proxy --config config.yaml --print-ca-path
```

Trust it only in the client you want to inspect. Do not add it to the system store. For Node
clients such as Claude Code, use `NODE_EXTRA_CA_CERTS`. That adds the CA to Node's normal trust
store, so TLS verification stays fully on.

### Claude Code through the proxy (requirement 7)

Start the proxy in one terminal, then in another:

```
# PowerShell
scripts/claude-via-proxy.ps1
# bash
scripts/claude-via-proxy.sh
```

The scripts set `HTTPS_PROXY=http://127.0.0.1:3636` and `NODE_EXTRA_CA_CERTS=<ca.pem>`, then
start `claude`. SSL verification is not disabled anywhere.

Prompt: `My email is jane.doe@example.com and my SSN is 123-45-6789`

- With the sample config (`email: redact`, `ssn: block`), Claude Code shows API error 403
  `blocked_by_dlp` with `data_types: ["email","ssn"]`. Nothing was sent to Anthropic.

  ![Claude Code request blocked by the proxy](docs/demo-block.png)

  Claude Code adds "Please run /login" to any 403, because it reads a 403 as an auth problem.
  A later prompt in the same conversation is blocked too, even after `/login`: Claude Code
  resends the whole history, which still contains the first prompt. That is why the proxy's
  message says the login is fine and tells the user to clear the conversation.
- With both types on `redact`, the model receives `[REDACTED_EMAIL]` and `[REDACTED_SSN]`, and the
  proxy logs one line such as:

  `{"event":"request","host":"api.anthropic.com","method":"POST","action":"redact","types":{"email":1,"ssn":1},"hints":{"email":["j***@example.com"],"ssn":["***-**-6789"]},"status":200,...}`

  ![Claude Code receives the redacted prompt](docs/demo-redact.png)

## 2. Design choices

**Kept simple on purpose.** It runs as a local CLI, with no Docker or service packaging (not
required by the brief). It binds to loopback (`127.0.0.1`) by default, so only local clients can
use it. The config is read with `yaml.safe_load`, so the file cannot run code.

**Plain asyncio streams, no proxy framework.** One task per client connection. I own the HTTP/1.1
parsing (`app/http1.py`), so framing and the "nothing unscanned leaves" rule are fully in my
hands. The cost is a parser to maintain, and HTTP/2 and WebSocket are not supported (ALPN is
pinned to `http/1.1`, and `Upgrade` gets 501).

**Request flow.**

1. A plain HTTP request is inspected, then forwarded.
2. `CONNECT` to a host in `ai_hosts` (exact, lower-cased match) gets `200`. The proxy then does a
   TLS handshake with a leaf certificate for that host, signed by the local CA, and runs the same
   pipeline on the decrypted requests.
3. `CONNECT` to any other host becomes a raw byte tunnel that is never decrypted. It stays open
   while either direction moves, and closes after `idle_timeout_seconds` of total silence.
4. Upstream TLS is always verified against the system trust store.

**Certificates** (`app/mitm.py`). An EC P-256 CA, one leaf key per process, and one cached
`SSLContext` per host. The cache does check-and-insert with no `await` in between, so concurrent
first requests to one host create exactly one certificate.

**Decision: where the CA key lives.** In this exercise the CA private key is a file in
`data/ca/` (`ca-key.pem`, owner-only where the OS supports it). That is simple, but anyone who
reads the file can intercept this machine's traffic to the AI hosts. In production the key does
not sit on disk:

- It is kept in a **secrets store**: AWS Secrets Manager (access control, audit and rotation) or
  HashiCorp Vault. For stronger protection use AWS KMS or CloudHSM, where the key never leaves the
  hardware and the proxy asks it to sign.
- Only the **private key** is secret. The CA certificate is public: clients need it to trust the
  proxy, so it is distributed to them (for example by MDM) and is not stored in the vault.
- **One CA per device, short-lived.** A company root CA, kept in the vault, signs a short-lived CA
  for each device, so one stolen key exposes one machine for a short time.
- The proxy gets access to the store through its own service identity, not a shared password,
  and the CA is trusted only in the client that is inspected, never in the system store.

**Body pipeline** (`app/http1.py`, `app/scan.py`).

- The body is read in full and decoded (chunked, gzip, deflate). Size is counted on the decoded
  bytes and checked while reading, so a gzip bomb never expands past `max_body_bytes`. What
  happens to a body over the limit is the "Oversized bodies" decision below.
- Body bytes change only after a redaction. A clean (or only logged) body goes upstream exactly as
  it was sent, still compressed if it came compressed. A redacted compressed body is forwarded
  decompressed, without `Content-Encoding`.
- JSON or text: a body is scanned as JSON when declared `application/json` or `+json`, **or**
  when it starts with `{` or `[` and parses, whatever the `Content-Type` says. Otherwise a label
  of `text/plain` would hide an escaped `@` from the text scan.
- JSON is scanned on decoded keys and string values, then re-serialized, so the result is always
  valid JSON. Text is scanned as UTF-8 (`surrogateescape`, so non-UTF-8 bytes survive unchanged).
- JSON that `json.loads` would reject is still JSON-scanned where possible, because the text scan
  misses escaped values: a UTF-8 BOM is stripped, and `NaN`/`Infinity` are parsed. If such a body
  needs a redaction that can't be written back as valid JSON, it gets 400. JSON declared in another
  charset (e.g. UTF-16) gets 400.
- `Content-Length` is computed from the final bytes in one function (`upstream_head`), so it is
  correct after a redaction. A chunked request is forwarded with a correct `Content-Length`.

**Policy** (`app/policy.py`). `decide()` takes the types found and returns the strongest action:
block > redact > log. A block is decided before any upstream socket is opened, so a blocked
request sends zero bytes upstream. The 403 body uses an Anthropic-style error envelope that
Claude Code displays:
`{"type":"error","error":{"type":"blocked_by_dlp","message":"Blocked by the DLP proxy: the request contains email, ssn. Your login is fine. Remove the data and clear the conversation (in Claude Code: /clear), because the history is resent with every message.","data_types":["email","ssn"]}}`

**Oversized bodies: pass through (decision).** The brief says to fail open, and scanning a huge
body is what can stall the proxy. So with `on_oversize: pass` (the default), a body over
`max_body_bytes` is **not scanned**: it is forwarded as it is, and an `oversize_skipped` error is
logged (host and a reason word only: `declared_length`, `chunked` or `decoded_size`). This keeps
the proxy fast and follows the brief. `on_oversize: reject` gives the old strict behaviour (413).

- *Declared length* over the limit: the proxy reads nothing, sends the head, and streams the body
  to the upstream as it arrives. *Chunked* over the limit: what was read so far goes out as one
  chunk and the rest is relayed chunk by chunk. *Compressed*: the original compressed bytes are
  forwarded with their `Content-Encoding`.
- **gzip size shortcut:** the last 4 bytes of a gzip stream are its original size, so a gzip body
  that claims more than the limit is skipped without decompressing it. Limitation: that field is
  only the size of the last member, modulo 2^32, and the sender controls it. It can only cause a
  skip, never extra work, because the real decode stays capped. But it means a small body can ask
  to skip the scan. A strict upstream decoder rejects a wrong size, so this gains little, but
  a lenient one might not.
- **The trade-off:** anyone who can make a body bigger than the limit bypasses the scan. That is
  why every skip is logged as an error and production should alert on it. A better answer is not
  to skip but to send the body to a separate scanning service (see section 6).
- Tests: `tests/builder/test_oversize_pass.py`. The locked 413 tests run with `on_oversize:
  reject` (set in `tests/conftest.py`), so they still check the strict mode.

**Fail open on a crash, and on size.** If the scan code raises, the original request (its original
body bytes) is forwarded and `inspection_error` is logged with the exception class name only.
Everything else that cannot be scanned fails **closed**, because forwarding it would be a known bypass:

| Case | Response |
|---|---|
| Body over the limit | forwarded unscanned (`on_oversize: pass`, default) or 413 (`reject`) |
| Unknown `Content-Encoding` (for example `br`) | 415 |
| JSON that cannot be fully inspected (too deep, not re-encodable, non-UTF-8 charset) | 400 |
| Repeated or comma-joined `Content-Type` | 400 |
| Request smuggling: `Content-Length` with `Transfer-Encoding`, or differing lengths | 400 |
| Head over 64 KiB | 431 |

`ProxyError` is re-raised before the broad `except`, so a 400 or 413 can never turn into a
fail-open forward.

**Not blocking the event loop.** Bodies of 64 KiB or more are scanned in `asyncio.to_thread`. Both
regexes are linear-time (ASCII classes, anchoring lookbehinds, no nested quantifiers). A test
checks that a small request is answered in under 1 s while a 5 MiB body is being scanned.

**Decision: two lanes for scanning (design, not built yet).** `asyncio.to_thread` does not fully
protect the event loop, because `re` holds the GIL: in my measurement a hostile 10 MiB body froze
the proxy for about 1.3 s. The fix I would build is to split traffic by size:

- **Fast lane:** normal small bodies are scanned inside the proxy, as now.
- **Slow lane:** a body over a size threshold (starting point: the current 64 KiB offload size,
  to be set from a latency benchmark, not guessed) is scanned in a **separate process**: a Python
  `ProcessPoolExecutor` first, and later a worker service that scales on its own. That process has
  its own memory and its own GIL, so a slow or crashing scan cannot freeze or kill the proxy.
- **Costs:** the body is copied to the other process, so use it only above the threshold. Give the
  slow lane its own timeout and limit on running scans. If it times out, the choice between fail
  open and fail closed is the same one as for oversized bodies, and it is logged.

Why not now: it adds a pool to start, stop and size, and the brief asks for clean code over
features. The in-process thread is enough for the brief's multi-MB bodies, and the limit is listed
in section 4.

**Logging** (`app/logs.py`). One JSON line per request: host, method, action, counts per type, at
most 3 masked hints (`j***@example.com`, `***-**-6789`), status and duration. No path, query,
header values or `str(exc)` are ever logged, and the 403 body names types only.

**Upstream and shutdown.** On connect or TLS failure the client gets 502, both sockets are closed,
and no task is leaked. Responses, including SSE streams, are relayed as they arrive, not buffered.
On Ctrl+C the proxy stops accepting, gives in-flight requests `shutdown_grace_seconds`, closes
everything and exits 0.

**Header hygiene.** Hop-by-hop headers and the tokens listed in `Connection` are removed, except
`Host` and `Content-Type`. A client cannot use `Connection: content-type` to make the upstream
see a different body type from the one that was scanned.

## 3. Detection trade-offs (`app/detectors.py`)

Each detector is one function that returns `Match(type, start, end, value)`.

**Email:**
`(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?![A-Za-z0-9-])`

- Catches the addresses people actually type: plus-addressing, dots, subdomains, multi-part TLDs
  (`a.b+tag@mail.example.co.uk`).
- Misses quoted local parts (`"john doe"@x.com`), IP-literal domains (`a@[10.0.0.1]`) and
  non-ASCII addresses. These are rare in prompts.
- Accepts some RFC-invalid forms such as `a..b@x.io`. For a DLP gate, over-matching costs one
  needless redaction, while under-matching costs a leak, so I lean towards matching.
- Does not catch obfuscation (`jane at example dot com`). That needs a different kind of
  detector.

**SSN:** `AAA-GG-SSSS` with dashes only, plus the SSA rules for numbers that are never issued:
area `000`, `666` or `9xx`; group `00`; serial `0000` (see `docs/ssn.md`). Digit neighbours are
excluded, so `1123-45-67890` and parts of longer dashed IDs do not match.

- Lower false positives than "any 9 digits", but `123456789` and `123 45 6789` pass. Matching
  those would flag phone numbers, order IDs and timestamps all day. In production I'd add them
  only with context (a nearby "SSN" or "social security" keyword).
- Numbers that are never issued are ignored and pass through: area `000`, `666` or `9xx`, group
  `00`, serial `0000`. That includes the SSA's advertising numbers (`987-65-4320` to `4329`) and
  ITINs (`9xx-xx-xxxx`, tax IDs in the same format). I chose precision over recall for these.
- A format check cannot tell whether a number was ever issued.

**Where detection runs:** on decoded JSON strings, so `jane@example.com` is caught. JSON keys
are scanned as well as values. Request bodies only: URLs, headers and responses are not scanned.

## Trade-offs: simplicity first

**Decision: keep everything in memory, in one process.** For the sake of simplicity the proxy
reads a whole request body into memory, scans it, redacts it, and sends it on with the right
`Content-Length`. One asyncio process does everything. If the work grows, the scan can be moved
to a sub-process or a worker later (see "Decision: two lanes for scanning" in section 2).

- **Why this is simpler.** A secret can never be split across two pieces, because the scanner
  always sees the whole body. Redaction changes the size, and the length is set once at the end.
  JSON is parsed once and stays valid. There are no queues, no shared state and no second process
  to start, stop or restart.
- **What it costs.** Memory is one body per request (up to 10 MiB, plus the JSON parse), and a big
  scan can hold up the event loop because `re` holds the GIL. Oversized bodies are not scanned at
  all (`on_oversize: pass`).
- **Why that is acceptable here.** The brief asks for clean, correct code over every feature,
  and its example bodies are small. The limit is set in config, every skip is logged as an error,
  and the memory cap is `max_body_bytes`.
- **How it moves later.** The scan is one function, `inspect_body(body, content_type, redact)`,
  that takes bytes and returns bytes, counts and hints. It has no connection state, so it can be
  called in a process pool or a worker service without changing the proxy around it.

**Other simple choices:** plain asyncio streams with my own HTTP/1.1 parser instead of a proxy
framework; HTTP/1.1 only; one upstream connection per request; one in-memory certificate cache.
Each is listed in section 4 with what I would do in production.

## 4. Known limitations

- **HTTP/1.1 only.** No HTTP/2, no WebSocket (`Upgrade` gets 501), no pipelining.
- **Request bodies only.** URL, query string, headers and responses are not inspected.
- **Whole-body buffering.** Up to 10 MiB per request in memory, and a JSON parse costs several
  times that. 100 hostile maximum-size requests could need over 1 GB. A body over the limit is
  not buffered: it is streamed through unscanned (or gets 413 with `on_oversize: reject`).
- **Oversized bodies are not inspected.** With the default `pass`, a body over the limit leaves
  with any email or SSN inside it. This is the accepted cost of failing open and is logged.
- **A hostile body can still freeze the loop.** The regexes are linear, but `re` holds the GIL,
  so one scan of a body just under the limit (for example `a@a.a.a.…`, 10 MiB) blocked the event
  loop for about 1.3 s in my measurement, even in `asyncio.to_thread`. A lower limit or a process
  pool (section 6) is the fix.
- **Sniffing gaps:** JSON with trailing garbage, a top-level JSON string, or UTF-16 JSON labelled
  as text is text-scanned, so an escaped `@` inside it passes.
- **Host matching is exact.** A new AI vendor subdomain is tunneled unscanned until it is added to
  `ai_hosts`. A client that ignores `HTTPS_PROXY`, or a host not on the list, bypasses inspection
  completely.
- **A block sticks to the conversation.** Chat clients resend the full history, so one blocked
  message blocks every later turn until the user clears the conversation. The 403 is also shown
  with Claude Code's "Please run /login" hint, which the brief's 403 triggers. The 403 message
  says the login is fine and how to recover. In production I'd rather redact the old turn and
  block only the new one, or use a status code that the client doesn't read as an auth error.
- **Cert-pinned clients** fail the MITM handshake. There is no automatic fallback to a tunnel.
- **SSN numbers that are never issued pass through**, including 9xx numbers such as ITINs (see §3).
- **Email TLDs are ASCII letters only**, so punycode TLDs (`xn--p1ai`) are missed.
- **JSON key collisions.** Keys are scanned and redacted too. If a redaction makes two keys in one
  object equal (`{"a@x.io":1,"b@x.io":2}`), the rebuilt object keeps only the later value.
- **Masked hints** reveal the first character of the local part (`a***@x.io`).
- **Long head wait.** The 600 s wait for a response head does not notice a client that has already
  disconnected, so that socket is held until the head arrives or the timeout passes.
- **One new upstream connection per request** (no pooling), and only one process with an in-memory
  cert cache.
- **CA key.** Anyone holding `ca-key.pem` can intercept this machine's traffic for the CA's
  lifetime. On Windows the file is only made read-only, not owner-only.

## 5. Bonus items

| Item | Status |
|---|---|
| gzip bodies | **Done**: gzip and deflate are decoded, scanned and size-limited (bomb-safe). Unknown encodings get 415 |
| Chunked inspection | **Done**: chunked bodies are decoded, scanned and re-sent with `Content-Length` |
| Response inspection | Not built: relay the response through the same scan. For SSE, scan each `data:` event with a small overlap buffer |
| Another detector | Not built: one function plus one entry in `DETECTORS`. Credit cards with a Luhn check would be next |
| Tunnel fallback for cert-pinned hosts | Not built: on a client TLS alert during the MITM handshake, remember the host for a while and tunnel the next `CONNECT` to it (and log that) |
| Latency benchmark | Not built: a pytest-benchmark or `hey`/`wrk` run through the proxy against the mock, reporting p50/p99 overhead per body size |

## 6. Taking it to production

**What breaks first: memory.** The proxy holds each request body in memory (see "Trade-offs"), so
at the scale of thousands of developers it runs out of memory before it runs out of anything
else. The first three steps, in order:

1. **Scale out.** Run many instances behind a load balancer, with a rate limit per user and a cap
   on the bytes of bodies in flight per instance. When an instance is full it answers `503 try
   again` instead of crashing.
2. **Run it as a container** (one image, a health check on `/healthz`, memory limits, autoscaling
   on memory and request wait time) so instances can be added and replaced automatically.
3. **Make sure all traffic goes through it.** Layers: DNS that points the AI hostnames at the
   proxy, a firewall rule that blocks AI traffic that does not come through the proxy, and an
   agent at the OS level on the device (next bullet).

Then, for large bodies, the **two-lane design** (section 2): big bodies are handled separately
from normal small ones, so one big upload cannot slow everyone else.

The rest of the list:

- **Traffic capture:** a system proxy alone is easy to bypass. A real endpoint agent captures
  traffic at the OS level (a WFP driver on Windows, a Network Extension on macOS) and maps
  connections to processes.
- **Protocols:** HTTP/2 (most AI web apps use it) and WebSocket.
- **Streaming scan** with an overlap window instead of full buffering (the overlap must be at
  least as long as the longest match), and a global in-flight byte budget that answers 503 under
  memory pressure. Oversized bodies would go to a **separate scanner service** (a worker pod with
  a queue, a timeout and its own fail-open or fail-closed choice) instead of being skipped.
- **CPU:** the two-lane design from section 2: big scans go to a separate process or worker
  service (`re` and `json` hold the GIL), and an upstream connection pool per host.
- **Policy and detectors** delivered and updated centrally, with per-app and per-user rules.
  More detectors (cards, keys and tokens, source code) and context scoring.
- **CA lifecycle:** per-device CA in the OS key store (non-exportable key), rotation, and
  installation by MDM.
- **Observability (how I would know it works):** metrics for requests, actions, latency (p50 and
  p99 per body size), memory use, and event-loop lag. Alerts on any `inspection_error` (fail open
  means a crashing scanner silently forwards everything), on a rising count of `oversize_skipped`
  (someone may be dodging the scan on purpose), and on memory or wait time near the limit. Log
  lines go to a SIEM. They already hold type, count, host and a masked hint, never a value.
- **Ownership:** a security team owns the host list, the policy and the detectors and changes
  them centrally. Developers cannot change them. The platform team owns the deployment and the
  alerts.
- **Health check:** an endpoint answered by the proxy itself on its own port, for the service
  watchdog and MDM checks.
- **Packaging:** a signed service with auto-update, a watchdog and a tamper-resistant config.

## 7. Tests

`uv run pytest -q` runs 213 tests:

The tests are grouped with pytest markers, so one group runs on its own:

| Marker | Tests | What it is |
|---|---|---|
| `acceptance` | 25 | End to end through the proxy: the brief's examples and edge cases. **These prove the brief.** Run `uv run pytest -m acceptance` |
| `security` | 18 | One test per failure mode (FM-n): fail open, gzip bomb, smuggling, no values in logs, shutdown |
| `protocol` | 18 | Tunnel idle rule, kept headers, response timeout |
| `unit` | 122 | Detectors, scanner, policy, config and Content-Type sniffing in isolation |
| `perf` | 1 | The event loop stays responsive during a 5 MiB scan |
| `builder` | 29 | Extra tests added during implementation |

The markers are set by file in `tests/conftest.py`, so the locked test files are untouched.

| File | What it covers |
|---|---|
| `test_detectors.py` | Detector unit tests, the brief's tricky cases, invalid SSNs, regex backtracking |
| `test_integration.py` | End to end through the proxy to a local mock server: redact, block, log, HTTPS MITM, tunnel |
| `test_scan.py`, `test_policy.py`, `test_config.py` | JSON and text scanning, precedence, config validation |
| `test_content_type.py` | JSON sniffing and repeated Content-Type |
| `test_timeouts_and_headers.py` | Tunnel idle rule, kept headers, response timeout |
| `test_risks.py` | One test per failure mode (FM-1 to FM-21): fail open, gzip bomb, smuggling, no values in logs, 502 on upstream TLS failure, graceful shutdown, ... |
| `test_perf.py` | The event loop stays responsive during a 5 MiB scan |
| `tests/builder/` | Internal tests added during implementation (Ctrl+C, failure paths, upstream, oversized bodies) |

The mock upstreams and a throwaway test CA are created in `tests/conftest.py`. No network access
is needed.

## 8. How I worked and time spent

Everything here was built with Claude Code, driven by **code-factory**, a Claude Code skill I
built for this kind of task. It is included in this repo: the skill is in
`.claude/skills/code-factory/` and its role agents are in `.claude/agents/cf-*.md`. Here is how it
works.

### The code-factory concept

Code-factory treats an AI coding agent as a small software team that runs a fixed, test-first
(ATDD) pipeline. Each stage has its own subagent with a narrow role and limited tools. The
orchestrator never writes code itself. It hands each stage to the right agent and moves the job
forward only when that stage's evidence exists.

```
brief -> intake -> [I approve the plan] -> spec -> tests -> build -> gate -> review -> report
           ^ clarifying questions             (locked)          (deterministic)
```

1. **Intake** reads the brief, asks clarifying questions until the requirements are clear (for
   example: what happens to a body over the scan limit, whether JSON keys are scanned, and the
   shape of the 403), then writes numbered requirements (FR-n, NFR-n) and a plan.
2. **Human gate:** nothing is built until I approve the plan. The decisions stay mine.
3. **Spec writer** turns the plan into [`docs/design.md`](docs/design.md): contract, invariants,
   security, acceptance scenarios and a **failure-mode list** (FM-n).
4. **Test writer** writes the acceptance tests from the spec **before any code exists**, with one
   risk test per failure mode. These tests are then **locked**: the gate checks a hash, so the
   builder cannot weaken a test to make it pass.
5. **Builder** implements the code until the locked tests pass. Its own extra tests go in
   `tests/builder/`.
6. **Gate:** a deterministic script, not an AI. It runs `uv sync`, ruff, `mypy --strict` and
   pytest, then a smoke boot and a contract fuzz, and checks the test lock. A failure sends the job back to the builder with the
   output.
7. **Reviewer:** an independent agent that looks for correctness and concurrency bugs, trust
   boundary and protocol issues, test gaming and bloat. It lists the critical logic I must audit
   myself. Its findings start another build round.
8. **Report:** a walkthrough of the decisions, what fails first at scale, the risk-to-test map and
   likely interview questions.

A change request after a finished job goes through the same pipeline as a **follow-up**: intake,
my approval, new locked tests, gate, review. This repo went through three versions:

- **v1:** the brief, in several gate and review rounds.
- **v2:** Content-Type sniffing and the repeated Content-Type check. The reviewer showed that
  JSON labelled `text/plain` was text-scanned, so an escaped `@` passed, and offered two fixes.
  I chose both.
- **v3:** recorded three fixes I made by hand: the tunnel idle rule, keeping Host and
  Content-Type, and the separate upstream response timeout.

In this repo you can see it in the locked acceptance and risk tests (`tests/`, one FM test per
failure mode), the builder tests (`tests/builder/`), and the IDs in `docs/design.md`. The
factory itself (skill, agent prompts, gate scripts) is in `.claude/`. Only its per-job working
files (round reports, older document versions) are left out of the repo.

### Where I overruled or corrected the AI

- **v2, a gap the reviewer found:** JSON sent as `text/plain` was text-scanned, so an escaped
  `@` (`\u0040`) passed. The reviewer offered two fixes (sniff JSON by content, reject a repeated
  Content-Type). I took both, because each closes a different bypass.
- **v3, bugs I found myself and fixed by hand:**
  - A raw tunnel was closed when one direction went quiet, even while the other was still
    sending. Now it closes only when both directions are idle.
  - A client could list `Content-Type` in `Connection` and have it stripped, so the upstream
    would read the body differently from how it was scanned. Host and Content-Type are now kept.
  - The 60 s idle timeout also limited the wait for the model's answer. A model can think for
    minutes, so the wait for the response head got its own 600 s timeout.
- **The 403 message:** the demo showed that Claude Code reads a 403 as a login problem and
  resends the blocked prompt with every turn. I rewrote the message to say the login is fine and
  to clear the conversation.

**My part:** answering intake's questions, approving the plans, deciding on the reviewer's
findings, writing the v3 fixes, and reviewing the code and the critical logic the reviewer flagged.

### Time spent

About 2 to 3 hours of my own time, spread over one day (3 December 2026).
