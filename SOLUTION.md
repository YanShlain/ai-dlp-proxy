# SOLUTION: Mini AI-Traffic DLP Proxy

A local HTTP/HTTPS proxy, in Python with asyncio, that intercepts traffic to AI services and
redacts, blocks or logs email addresses and US Social Security Numbers in request bodies before
they leave the machine.

**In short**

- The proxy reads each request body and redacts, blocks (403) or logs emails and SSNs, as the
  config says (section 1.2). Logs never hold a value, only type, count and masked hints (2.11).
- Only hosts in `ai_hosts` are decrypted (MITM) or inspected, on HTTPS and plain HTTP. Other
  traffic passes through untouched (2.2, 2.3).
- JSON is parsed, so escaped values such as `jane\u0040example.com` are caught (2.6). Text is
  normalized first (2.17).
- It fails open only if the scan code crashes (2.8). A request that cannot be scanned is refused.
  A blocked request sends nothing upstream.
- Biggest limitation: the whole body is buffered (2.5), so a body over 10 MiB is passed unscanned
  and logged (2.7). See section 3 for the rest.

- Code: `app/` (9 small modules, about 1,450 lines)
- Tests: `tests/`, 116 pytest tests (about 12 s)
- Full specification: [`docs/design.md`](docs/design.md). Code comments and test names cite its
  IDs (FR-n requirements, FM-n failure modes).
- SSN background: [`docs/ssn.md`](docs/ssn.md)

## 1. How to run it

### 1.1. Run the proxy

Requirements: Python 3.12+, [uv](https://docs.astral.sh/uv/). Claude Code only for the demo.

```
uv sync
uv run dlp-proxy --config config.yaml      # listens on 127.0.0.1:3636, Ctrl+C stops cleanly
```

By default the proxy listens on port **3636** on localhost (127.0.0.1). It inspects only traffic
to `api.anthropic.com` and `api.openai.com`. Traffic to other hosts passes through unchecked. A
prompt with an SSN is blocked, and an email address is replaced with a placeholder. To change
these defaults, see section 1.2.

### 1.2. Configuration (`config.yaml`)

An invalid config stops the proxy at startup with exit code 2 and a `config error:` message
(see 2.14).

```yaml
listen_host: 127.0.0.1
listen_port: 3636
ai_hosts: [api.anthropic.com, api.openai.com]   # Man-In-The-Middle only these; tunnel everything else
policy:                                        # every type must be listed
  email: redact                                # redact | block | log
  ssn: block
max_body_bytes: 10485760                       # decoded size
on_oversize: pass                              # pass (default) | reject (413)
idle_timeout_seconds: 60
upstream_response_timeout_seconds: 600         # a model call can think for minutes
shutdown_grace_seconds: 5
```


| Key | Value | Purpose |
|---|---|---|
| `listen_host` | `127.0.0.1` | The address the proxy listens on. Loopback means only programs on this machine can use it. |
| `listen_port` | `3636` | The port clients use as their proxy, for example `HTTPS_PROXY=http://127.0.0.1:3636`. Allowed range: 0–65535. |
| `ai_hosts` | `api.anthropic.com`, `api.openai.com` | The only hosts the proxy opens and inspects (MITM, Man-In-The-Middle). Traffic to any other host passes through a tunnel unread. Entries must be bare host names, with no scheme, path, port or `*`. Matching is exact and ignores case and a trailing dot. |
| `policy.email` | `redact` | What to do when a request body has an email address. `redact` replaces it and sends the request on. |
| `policy.ssn` | `block` | What to do when a request body has a US SSN. `block` refuses the request, so it never reaches the AI service. |
| | | Both policy keys are required. Each can be `redact`, `block` or `log`. `log` only records the finding (type, count and host, never the value) and forwards the body unchanged. |
| `ssn_strict` | `false` | `false` matches every `AAA-GG-SSSS`, as the brief says. `true` also skips numbers that are never issued (area `000`, `666` or `9xx`, group `00`, serial `0000`). See 2.16. |
| `max_body_bytes` | `10485760` (10 MiB) | The largest body that gets scanned, measured after decoding (for example after gzip is unpacked). It also guards against compression bombs. |
| `on_oversize` | `pass` | What happens to a body over that limit. `pass` sends it on without a scan and logs an error (fails open, as the brief asks). `reject` returns `413`. |
| `ca_dir` (optional) | `data/ca` | Where the proxy's own CA certificate and key are stored. It uses that CA to sign certificates for the AI hosts. Clients must trust this CA. If the `DATA_DIR` environment variable is set, the default is `$DATA_DIR/ca`. |
| `idle_timeout_seconds` | `60` | How long a connection can go without activity before it closes. A raw tunnel closes only when both directions have been idle (FR-22). |
| `upstream_response_timeout_seconds` | `600` | How long to wait for the AI service to send the start of its response (the status line and headers). A non-streaming model call can think for minutes, so this is longer than the idle timeout. It applies only to that wait (FR-24). |
| `shutdown_grace_seconds` | `5` | On shutdown, how long open connections get to finish before they are cut. |

### 1.3. Trusting the CA

On first start the proxy creates a local CA in `data/ca/` (`ca.pem`, and `ca-key.pem` with
owner-only permissions where the OS supports it). Print the path with:

```
uv run dlp-proxy --config config.yaml --print-ca-path
```

Trust it only in the client you want to inspect. Do not add it to the system store. For Node
clients such as Claude Code, use `NODE_EXTRA_CA_CERTS`. That adds the CA to Node's normal trust
store, so TLS verification stays fully on.

Other clients take the same `ca.pem`: `curl --cacert <ca.pem>`, or `SSL_CERT_FILE` /
`REQUESTS_CA_BUNDLE` for Python. These replace the client's CA list instead of adding to it, so
other HTTPS hosts fail verification. For more than a quick test, give them a bundle that holds
both the system CAs and `ca.pem`.

On Windows, the built-in `curl` also checks whether the certificate was revoked, and this local
CA has no revocation list, so the request fails. Add `--ssl-no-revoke`; certificate verification
stays on.


### 1.4. How to test the DLP proxy on Claude Code requests

To send Claude Code's traffic through the proxy, start the proxy in one terminal, then in another:

```
# PowerShell
scripts/claude-via-proxy.ps1
# bash
scripts/claude-via-proxy.sh
```

The scripts set `HTTPS_PROXY=http://127.0.0.1:3636` and `NODE_EXTRA_CA_CERTS=<ca.pem>`, then
start `claude`. SSL verification is not disabled anywhere.

Prompt: `My email is jane.doe@example.com and my SSN is 123-45-6789`

- With the default config (`email: redact`, `ssn: block`), Claude Code shows API error 403
  `blocked_by_dlp` with `data_types: ["email","ssn"]`. Nothing was sent to Anthropic.

  ![Claude Code request blocked by the proxy](docs/demo-block.png)

  Claude Code adds "***Please run /login***" to any 403, because it reads a 403 as an auth problem.
  A later prompt in the same conversation is blocked too, even after `/login`: Claude Code
  resends the whole history, which still contains the first prompt. That is why the proxy's
  message says the login is fine and tells the user to clear the conversation.

- With both types on `redact`, the model receives `[REDACTED_EMAIL]` and `[REDACTED_SSN]`, and the
  proxy logs one line such as:

  ```
  {"event":"request","host":"api.anthropic.com","method":"POST","action":"redact","types":{"email":1,"ssn":1},"hints":{"email":["j***@example.com"],"ssn":["***-**-6789"]},"status":200,...}
  ```

  ![Claude Code receives the redacted prompt](docs/demo-redact.png)

## 2. Design decisions and trade-offs

**2.1** The proxy uses Python's `asyncio` streams and its own small HTTP/1.1 parser
(`app/http1.py`). Each client connection runs in its own task. This option is preferable because
it gives full control over how a request body is read, so nothing is sent to the AI service
before the body is scanned. The same parser lets the proxy reject ambiguous requests (see 2.8).

The Claude Code, Anthropic and OpenAI SDKs work, because they stream answers with SSE, which
runs over HTTP/1.1. HTTP/2 clients fall back to HTTP/1.1 and still work.

- **WebSocket gets 501.** The proxy cannot read WebSocket messages, so a prompt sent in one
  would skip the scan. The proxy answers every `Upgrade` request with 501 on AI hosts and on all
  plain HTTP. HTTPS to other hosts is a raw tunnel, so WebSocket works there as usual.
- **Some AI features do not work.** A feature that works only over WebSocket, such as OpenAI's
  Realtime API (live voice chat), does not work through the proxy.

**Why not an existing tool:**

- mitmproxy and proxy.py read and fix requests in their own way. The fail-closed rules would then
  depend on outside code. mitmproxy is also a large dependency, and it would hide the work the
  requirements ask to show.
- aiohttp and FastAPI are web servers, not proxies. They cannot tunnel `CONNECT` or do TLS MITM.

---
**2.2** Plain HTTP is scanned only for hosts in `ai_hosts`, so traffic that has nothing to do with
AI is never redacted or blocked. Plain HTTP to other hosts is forwarded as sent.

The proxy does not scan these requests, but it still checks how each one marks the end of its
body. A request that marks it in two conflicting ways (request smuggling) gets 400.

**The four paths:**

- **AI hosts over plain HTTP:** scanned, then forwarded.
- **AI hosts over HTTPS:** decrypted, scanned, and sent on over verified TLS.
- **Other plain HTTP hosts:** forwarded without a scan.
- **Other HTTPS hosts:** tunneled and never decrypted (from the original requirements).

**How a host is matched:**

- The host is taken from the request URL or the `CONNECT` target, never from the `Host` header,
  so a client cannot fake it.
- Hosts must match exactly. Case and a trailing dot are ignored. The rule is predictable, but a
  new AI service or subdomain must be added by hand.

**Why not the alternatives:**

- **Scan plain HTTP for every host.** It would redact or block traffic that has nothing to do
  with AI.
- **Wildcards** (`*.openai.com`). The list is shorter, but a wildcard can match more hosts than
  intended. Wildcards can be added later.

---
**2.3** To decrypt HTTPS to an AI host, the proxy shows the client a certificate for that host,
signed by the local CA (see 1.3). Each certificate is made the first time its host is used, then
kept in memory (`app/mitm.py`). All these certificates share one key, made once when the proxy
starts. The CA key and the shared key are both EC P-256. This option is preferable because the
first connection to a new host needs only a quick signature, not a new key.

**What this means:**

- Only hosts in `ai_hosts` get a certificate, so the cache stays small.
- If the shared key leaks, it works for every AI host.
- Certificates are made again after each restart.
- Many first requests to one host at the same time still create exactly one certificate. An
  asyncio task can pause only at an `await`, and the cache is checked and filled with no `await`
  in between, so no lock is needed.

**Why not the alternatives:**

- **RSA 2048 keys.** They are slower to create and larger, and every modern client supports
  P-256.
- **A new key per host.** A leak would affect only one host, but the first connection to each host
  would be slower.

---
**2.4** The CA private key is stored in a file, `data/ca/ca-key.pem`, created on first start and
readable only by its owner. On Windows that file mode has no effect, so the key is protected only
by the folder's normal permissions. This option is preferable because it is simple and needs no
other storage.

As an alternative, the CA private key could be stored in the macOS Secure Enclave, a security
chip in modern Macs. The key is created inside the chip and can never be copied out, so malware
cannot steal it, even with admin rights. The proxy asks the chip to sign each new host
certificate through Apple's Security framework.

In production the key would move to a secrets store (such as HashiCorp Vault), to hardware (AWS
KMS or an HSM), or to a short-lived CA per device, which are safer but need more setup.

---
**2.5** The whole request body is read into memory and decoded (chunked, gzip, deflate) before the
scan. This option is preferable because the scanner always sees the whole body, so a value cannot
hide across chunks or inside compression, and `Content-Length` is set once from the final bytes.
The size limit counts decoded bytes, so a gzip bomb cannot grow past it. A clean body is forwarded
with its original bytes, still compressed if it came compressed. A redacted body is sent
uncompressed. A chunked body is always sent as one body with a `Content-Length` header. The cost is
memory: up to 10 MiB per request, plus the JSON parse.

As an alternative, the body could be scanned chunk by chunk with an overlap window. It uses little
memory, but `Content-Length` would be sent before a redaction changes the size.

---
**2.6** JSON bodies are parsed, and their decoded keys and string values are scanned. A body is
treated as JSON if it is declared JSON, or if it starts with `{` or `[` and parses, so a
`text/plain` label cannot hide it. This option is preferable because an escaped email such as
`jane\u0040example.com` is caught, and a redacted body stays valid JSON. JSON that cannot be fully
inspected (too deep, in another charset, or not writable after a redaction) gets 400 instead of a
weaker text scan. JSON followed by more text (`{"a":1} jane@x.com`) also gets 400. If a key
repeats in one object, a redacted body keeps every pair, in order.

As an alternative, a text scan of the raw body would be simpler, but it misses escaped values, and
a redaction can break the JSON.

---
**2.7** A body over `max_body_bytes` (10 MiB) is forwarded unscanned, and an `oversize_skipped`
error is logged (`on_oversize: pass`, the default). This option is preferable because the original
requirements ask the proxy to fail open, and large prompts, such as a pasted log, are normal. The
cost: anyone who makes a body bigger than the limit avoids the scan, so production should alert on
these errors. `on_oversize: reject` returns 413 instead.

As an alternative, the proxy could scan large bodies anyway, but the scan holds Python's GIL, so
every other request would wait. A separate scanning service could scan them without that cost, but
it is one more service to build and run (see section 6).

---
**2.8** If the scan code crashes, the original request is forwarded, and `inspection_error` is
logged with the exception class name only, as the original requirements ask. Everything else that
cannot be scanned is refused: an unknown `Content-Encoding` (for example `br`) gets 415, JSON that
cannot be fully inspected, a repeated `Content-Type` or request smuggling gets 400, and a head
over 64 KiB gets 431. This option is preferable because a crash is a bug in the proxy, but a
request that cannot be scanned may be a way around the scan. The cost: a scanner bug lets that
request through unscanned, so production should alert on `inspection_error`.

As an alternative, the proxy could fail closed on a crash too, but that goes against the
requirements, and one scanner bug would block all AI traffic.

---
**2.9** Bodies of 64 KiB or more are scanned in a separate thread (`asyncio.to_thread`), and both
regexes run in linear time. This option is preferable because small requests stay fast while a
large body is scanned, and a hostile input cannot make the regexes slow. The cost: Python's `re`
holds the GIL, so a hostile 10 MiB body still froze the proxy for about 1.3 s in a test (see 2.10).

As an alternative, the RE2 engine guarantees linear time, but it is a native dependency and has no
lookbehind, which both patterns use.

---
**2.10** Designed but not built: a body over a threshold (starting at 64 KiB) is scanned in a
separate process, first a `ProcessPoolExecutor` and later a worker service. That process has its
own memory and its own GIL, so a slow or crashing scan cannot freeze or kill the proxy. It is not
built now, because it adds a pool to start, stop and size, and the thread from 2.9 is enough for
the multi-MB bodies in the requirements. The cost: each large body is copied to the other process,
and the slow lane needs its own timeout.

As an alternative, every body could go to the pool, but small requests would pay the copy cost for
nothing.

---
**2.11** Each request writes one JSON log line with the host, method, action, count per type, up
to 3 masked hints (`j***@example.com`, `***-**-6789`), status and duration. The path, query,
header values and exception messages are never logged. This option is preferable because the logs
can be stored and shared without leaking values, and one JSON line per request is easy to search.

As an alternative, a hash of each value would allow matching across requests, but there are only
about a billion SSNs, so a hash can be reversed by trying them all.

---
**2.12** Responses, including SSE streams, are relayed as they arrive, so AI answers appear word by
word. The wait for the response head has its own timeout of 600 s, and every other wait uses 60 s.
This option is preferable because a model can think for minutes before it answers, and a dead
connection is still noticed within 60 s. A raw tunnel closes only when both directions have been
idle, because closing it when one side was quiet cut off long downloads.

As an alternative, one 600 s timeout for every wait would be simpler, but a dead connection could
hang for 10 minutes.

---
**2.13** Hop-by-hop headers, and the headers named in `Connection`, are removed before forwarding,
except `Host` and `Content-Type`. This option is preferable because otherwise a client could send
`Connection: content-type` and make the server read the body as a different type from the one
that was scanned.

As an alternative, the proxy could reject such a request, which is clearer, but it would refuse
requests that are otherwise fine.

---
**2.14** The proxy does not start unless the config file is valid and gives every data type an
action (`redact`, `block` or `log`). Unknown keys are errors too, and a problem stops the proxy
with a one-line `config error:` message. This option is preferable because the proxy never runs
with a partial policy, and a typo in a key name is caught at once.

As an alternative, a default action for missing types would keep old files working, but a
forgotten type would only be logged, and its data would leave the machine.

---
**2.15** Only request bodies are scanned, not URLs, headers or responses. This option is
preferable because prompts and pasted data are sent in the request body, and one scan path keeps
this version small. The cost: data in a URL, a header or a model's answer is not caught.

As an alternative, responses could be scanned too, but streamed answers need an overlap buffer,
and it adds delay (see section 5).

---
**2.16** By default every `AAA-GG-SSSS` number is treated as an SSN. This option is preferable
because the brief defines the format only, and a missed fake or test number is a leak, while an
extra match costs one redaction. The config key `ssn_strict: true` switches on the SSA rules for
numbers that are never issued (area `000`, `666` or `9xx`, group `00`, serial `0000`).
`docs/ssn.md` explains the rules, and section 4 has the details.

As an alternative, the strict rules could be the default, which flags fewer test numbers and ITINs
but misses a fake SSN such as `900-12-3456`.

---
**2.17** Before the detectors run, the text is normalized. Invisible characters (soft hyphen,
zero-width space, word joiner) are removed, and full-width characters, `%40` and `&#64;` become
plain ASCII. Unicode dashes (U+2010 to U+2015, such as the en dash and em dash, and the minus
sign U+2212) become `-`. Each match is mapped back to the original text, so only that span is
redacted and the rest stays byte for byte. This option is preferable because a hidden character
or an encoded `@` no longer hides a value, and plain ASCII text skips the step at no cost. The
cost: a large body packed with such characters is slower to scan, because each one goes through a
Python loop instead of one `re` call.

As an alternative, the detector regexes could allow these characters inside a match, but the
patterns would become hard to read and still miss new tricks.

---
## 3. Known limitations

The cost of each design decision is listed with it in section 2. These are the other limitations.

- **No HTTP pipelining.**
- **Sniffing gaps:** a top-level JSON string, UTF-16 JSON labelled as text, or JSON with invalid
  UTF-8 is text-scanned, so an escaped `@` inside it passes.
- **Clients that ignore the proxy.** A client that ignores `HTTPS_PROXY` bypasses inspection
  completely.
- **A block sticks to the conversation.** Chat clients resend the full history, so one blocked
  message blocks every later turn until the user clears the conversation. In production, a better
  choice is to redact the old turn and block only the new one, or to use a status code that the
  client does not read as an auth error.
- **Started by hand.** The proxy is a local command. It does not start at boot, and there is no
  central control.
- **A gzip body can claim to be oversized.** The proxy trusts the size in the last 4 bytes of a
  gzip stream, so a small body that claims more than the limit skips the scan.
- **Cert-pinned clients** fail the MITM handshake. There is no automatic fallback to a tunnel.
- **Look-alike forms that are not normalized:** other percent-encoded characters (`%2E` for a
  dot), and a digit or `-` right after an email's TLD (`jane@corp.com-based`).
- **Email TLDs are ASCII letters only**, so punycode TLDs (`xn--p1ai`) are missed.
- **JSON key collisions.** Keys are scanned and redacted too. If a redaction makes two keys in one
  object equal (`{"a@x.io":1,"b@x.io":2}`), both pairs are kept, so the upstream gets a repeated
  key. Many JSON parsers then keep only the later value.
- **Masked hints** reveal the first character of an email's local part (`a***@x.io`).
- **Long head wait.** The 600 s wait for a response head does not notice a client that has already
  disconnected, so that socket is held until the head arrives or the timeout passes.
- **One new upstream connection per request** (no pooling), and only one process.

## 4. Detection trade-offs

Each detector (`app/detectors.py`) is one function that returns `Match(type, start, end, value)`.

**Email:**
`(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?![A-Za-z0-9])`

- Catches the addresses people actually type: plus-addressing, dots, subdomains, multi-part TLDs
  (`a.b+tag@mail.example.co.uk`).
- Misses quoted local parts (`"john doe"@x.com`), IP-literal domains (`a@[10.0.0.1]`) and
  non-ASCII addresses. These are rare in prompts.
- Accepts some RFC-invalid forms such as `a..b@x.io`. For a DLP gate, over-matching costs one
  needless redaction, while under-matching costs a leak, so matching is preferred.
- A hyphen right after the address does not stop the match: in `jane@corp.com-based`, the
  address `jane@corp.com` is still found. An earlier version refused this match, so the whole
  address leaked. Hyphens inside a domain (`a@my-corp.co-op.org`) still match as one address.
- Hidden characters, full-width forms and `%40` / `&#64;` are caught after normalization (see
  2.17). Written-out forms (`jane at example dot com`) are not. That needs a different kind of
  detector.

**SSN:** `AAA-GG-SSSS` with dashes only. Unicode dashes (en dash, em dash, minus sign and the
others in 2.17) count as dashes after normalization, so `123–45–6789` is found. With
`ssn_strict: true` it also applies the SSA rules for numbers that are never issued: area `000`,
`666` or `9xx`; group `00`; serial `0000` (see 2.16 and `docs/ssn.md`). The default is `false`,
so these numbers are matched. Digit neighbours are excluded, so `1123-45-67890` and parts of
longer dashed IDs do not match.

- Lower false positives than "any 9 digits", but `123456789` and `123 45 6789` pass. Matching
  those would flag phone numbers, order IDs and timestamps all day. In production they should be
  added only with context (a nearby "SSN" or "social security" keyword).
- With `ssn_strict: true`, the never-issued rules also skip the SSA's advertising numbers
  (`987-65-4320` to `4329`) and ITINs (`9xx-xx-xxxx`, tax IDs in the same format).
- A format check cannot tell whether a number was ever issued.

**Tricky inputs.** These are inputs that often trip a simple regex, and what the proxy does with
each one.

| Email input | Example | Result |
|---|---|---|
| Plus tag, subdomains, multi-part TLD | `a.b+tag@mail.example.co.uk` | Caught |
| Upper case | `JANE@EXAMPLE.COM` | Caught |
| Punctuation around it | `<a@b.io>`, `a@b.io.`, `mailto:x@y.io` | Caught, without the punctuation |
| Hyphen right after it | `jane@corp.com-based` | Caught |
| JSON escape | `jane\u0040example.com` | Caught (JSON is parsed) |
| Hidden or look-alike characters | zero-width space, soft hyphen, full-width `＠`, `%40`, `&#64;` | Caught (normalization, 2.17) |
| Shapes that are not emails | `foo@bar`, `@handle`, `react@18.3.1` | Not flagged (correct) |
| Written out | `jane at example dot com` | Missed |
| Quoted, IP-literal or non-ASCII | `"john doe"@x.com`, `a@[10.0.0.1]`, `jané@exämple.com` | Missed (rare in prompts) |

| SSN input | Example | Result |
|---|---|---|
| Normal, in text or parentheses | `SSN: 123-45-6789.`, `(123-45-6789)` | Caught |
| Fake-looking numbers | `000-12-3456`, `666-12-3456`, `900-12-3456` | Caught (`ssn_strict: false`, 2.16) |
| Unicode dashes | `123–45–6789` | Caught (normalization, 2.17) |
| Part of a longer number | `1123-45-67890`, `123-45-6789-1` | Not flagged (correct) |
| Phone numbers and dates | `555-123-4567`, `2024-12-31` | Not flagged (correct) |
| No dashes, or spaces | `123456789`, `123 45 6789` | Missed on purpose: the brief defines `AAA-GG-SSSS`, and any 9 digits would flag order IDs and timestamps |

| Body input | Result |
|---|---|
| Email or SSN in a JSON key, nested arrays, repeated keys | Caught, and the body stays valid JSON |
| JSON sent as `text/plain` | Parsed as JSON (2.6) |
| Chunked, gzip or deflate body | Decoded, then scanned. `br` gets 415 |
| Multi-MB body | Scanned in a worker thread (2.9) |
| JSON followed by more text | 400, never forwarded (2.6) |
| JSON with an invalid UTF-8 byte | Text-scanned, so an escaped `@` after the bad byte passes (section 3) |

## 5. Bonus items

| Item | Status |
|---|---|
| gzip bodies | **Done**: gzip and deflate are decoded, scanned and size-limited (bomb-safe). Unknown encodings get 415 |
| Chunked inspection | **Done**: chunked bodies are decoded, scanned and re-sent with `Content-Length` |
| Response inspection | Not built: relay the response through the same scan. For SSE, scan each `data:` event with a small overlap buffer |
| Another detector | Not built: one function plus one entry in `DETECTORS`. Credit cards with a Luhn check would be next |
| Tunnel fallback for cert-pinned hosts | Not built: on a client TLS alert during the MITM handshake, remember the host for a while and tunnel the next `CONNECT` to it (and log that) |
| Latency benchmark | **Done**: `uv run python -m scripts.bench` (numbers below) |

Latency numbers: 200 small JSON requests (301 bytes) over plain HTTP to the local mock upstream,
sent directly and through the proxy, with the host in `ai_hosts` so the body is scanned. Machine:
AMD Ryzen 7 7735HS (16 threads), Windows 11, Python 3.12.

| Case | p50 | p99 |
|---|---|---|
| Direct to the mock | 4.39 ms | 6.99 ms |
| Through the proxy | 5.62 ms | 7.14 ms |
| One 5 MiB body, direct | 21.3 ms | |
| One 5 MiB body, through the proxy | 225.7 ms | |

The proxy adds about 1.2 ms at p50 for a small request. The 5 MiB body is one run, not a
percentile. Its extra cost comes from reading the whole body, decoding it, parsing the JSON and
scanning it in a worker thread, and it is a single sample, so treat it as a rough size only.

## 6. Taking it to production

**What breaks first: memory.** The proxy holds each request body in memory (see section 2.5), so
at the scale of thousands of developers it runs out of memory before it runs out of anything
else. The first three steps, in order:

1. **Scale out.** Run many instances behind a load balancer, with a rate limit per user and a cap
   on the bytes of bodies in flight per instance. When an instance is full it answers `503 try
   again` instead of crashing.
2. **Run it as a container** (one image, a health check on `/healthz`, memory limits, autoscaling
   on memory and request wait time) so instances can be added and replaced automatically.
3. **Make sure all traffic goes through it.** A system proxy alone is easy to bypass. Layers: DNS
   that points the AI hostnames at the proxy, a firewall rule that blocks AI traffic that does not
   come through the proxy, and an endpoint agent that captures traffic at the OS level (a WFP
   driver on Windows, a Network Extension on macOS) and maps connections to processes.

Then, for CPU, the **two-lane design** (section 2.10): big scans go to a separate process or worker
service (`re` and `json` hold the GIL), so one big upload cannot slow everyone else. Add an
upstream connection pool per host as well.

The rest of the list:

- **Protocols:** HTTP/2 (most AI web apps use it) and WebSocket.
- **Streaming scan** with an overlap window instead of full buffering (the overlap must be at
  least as long as the longest match). The body goes upstream chunked, so no `Content-Length` is
  needed before the scan ends. Add a global in-flight byte budget that answers 503 under
  memory pressure. Oversized bodies would go to a **separate scanner service** (a worker pod with
  a queue, a timeout and its own fail-open or fail-closed choice) instead of being skipped.
- **Policy and detectors** delivered and updated centrally, with per-app and per-user rules.
  More detectors (cards, keys and tokens, source code) and context scoring.
- **CA lifecycle:** a non-exportable key (see 2.4), rotation, and installation by MDM.
- **Observability (how I would know it works):** metrics for requests, actions, latency (p50 and
  p99 per body size), memory use, and event-loop lag. Alerts on any `inspection_error` (fail open
  means a crashing scanner silently forwards everything), on a rising count of `oversize_skipped`
  (someone may be dodging the scan on purpose), and on memory or wait time near the limit. Log
  lines go to a SIEM. They already hold type, count, host and a masked hint, never a value.
- **Ownership:** a security team owns the host list, the policy and the detectors and changes
  them centrally. Developers cannot change them. The platform team owns the deployment and the
  alerts.
- **Packaging:** a signed service with auto-update, a watchdog and a tamper-resistant config.

## 7. Tests

```
uv run pytest -q
uv run ruff check .
uv run mypy --strict app tests
```

The tests are grouped with pytest markers, so one group runs on its own:

| Marker | Tests | What it is |
|---|---|---|
| `acceptance` | 51 | End to end through the proxy: the brief's examples and edge cases, and which hosts are inspected on plain HTTP. **These prove the brief.** Run `uv run pytest -m acceptance` |
| `security` | 18 | One test per failure mode (FM-n): fail open, gzip bomb, smuggling, no values in logs, shutdown |
| `unit` | 47 | Detectors and text normalization in isolation |

Each requirement of the brief (`docs/ORIGINAL_REQUIREMENTS.md`), the code that does it, and the
test that proves it:

| Brief item | Code | Test |
|---|---|---|
| 1 Proxy | `app/server.py` (`_handle`, `_connect`), `app/mitm.py`, `app/config.py` | `test_example_plain_http_redacts_json_body`, `test_example_mitm_https_redacts_for_ai_host`, `test_example_non_ai_host_is_tunneled_untouched`, `test_example_twenty_parallel_requests_all_succeed`, `tests/test_passthrough.py` |
| 2 Detection | `app/detectors.py`, `app/scan.py` (`normalize`), `ProxyServer._scan` (worker thread) | `tests/test_detectors.py`, `test_risk_fm12_detector_backtracking`, `test_risk_fm37_scan_helper_keeps_offload_and_original_bytes` |
| 3 Bodies | `app/scan.py` (`inspect_body`), `app/http1.py` (`read_body`, `upstream_head`) | `test_example_json_key_redacted_through_proxy`, `test_example_chunked_request_forwarded_with_content_length`, `test_risk_fm15_content_length_updated_after_redaction`, `test_risk_fm18_escaped_values_are_detected`, `test_risk_fm36_duplicate_json_keys_kept_after_redaction` |
| 4 Policy | `app/policy.py` (`decide`), `app/config.py` | `test_example_block_returns_403_envelope_and_sends_nothing`, `test_example_mixed_actions_redact_ssn_keep_email`, `test_example_log_forwards_unchanged_and_logs_counts` |
| 5 Security | `app/logs.py`, `ProxyServer._scan` (fail open), `_forward` (502), `ProxyServer.stop` | `test_risk_fm1_inspection_crash_fails_open`, `test_risk_fm8_no_sensitive_values_in_logs`, `test_risk_fm5_upstream_unreachable_gets_502`, `test_risk_fm6_upstream_tls_failure_gets_502`, `test_risk_fm14_graceful_shutdown_with_requests_in_flight` |
| 6 Tests | `tests/test_detectors.py`, `tests/test_integration.py` | `uv run pytest -q` |
| 7 Claude Code | `scripts/claude-via-proxy.ps1`, `scripts/claude-via-proxy.sh`, SOLUTION.md 1.4 | manual run, `docs/demo-redact.png`, `docs/demo-block.png` (no automated test) |

The markers are set by file in `tests/conftest.py`, so the locked test files are untouched. The
mock upstreams and a throwaway test CA are created in `tests/conftest.py`. No network access
is needed.

## 8. How I worked and time spent

**Time spent:** about a little bit more than 4 hours of my own time, over a few days.

Everything here was built with Claude Code, driven by **code-factory**, a Claude Code skill I
built for this kind of task. It is included in this repo: the skill is in
`.claude/skills/code-factory/` and its role agents are in `.claude/agents/cf-*.md`. Here is how it
works.

### 8.1. The code-factory concept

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
   pytest, then a smoke boot and a contract fuzz, and checks the test lock. A failure sends
   the job back to the builder with the output.
7. **Reviewer:** an independent agent that looks for correctness and concurrency bugs, trust
   boundary and protocol issues, test gaming and bloat. It lists the critical logic I must audit
   myself. Its findings start another build round.
8. **Report:** a walkthrough of the decisions, what fails first at scale, the risk-to-test map and
   likely interview questions.

A change request after a finished job goes through the same pipeline as a **follow-up**: intake,
my approval, new locked tests, gate, review. This repo went through three versions:

- **v1:** the brief, in several gate and review rounds.
- **v2:** Content-Type sniffing and the repeated Content-Type check (see 8.2).
- **v3:** three fixes I made by hand (see 8.2).

In this repo you can see it in the locked acceptance and risk tests (`tests/`, one FM test per
failure mode), the builder tests (`tests/builder/`), and the IDs in `docs/design.md`. The
factory itself (skill, agent prompts, gate scripts) is in `.claude/`. Only its per-job working
files (round reports, older document versions) are left out of the repo.

### 8.2. Where I overruled or corrected the AI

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
