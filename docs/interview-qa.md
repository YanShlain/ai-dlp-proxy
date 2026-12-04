# Interview practice: questions and answers

Notes from a mock interview on the DLP proxy (3 December 2026). Each item has the question, the
answer Yan gave, and what to add so the answer holds up. Short and plain on purpose.

## 1. Why is SSN detection strict and email detection loose?

**Challenge.** For email, SOLUTION.md says over-matching is cheaper than leaking. For SSN, the
detector skips numbers that cannot be real (area `000`, `666`, `9xx`, group `00`, serial `0000`).
The brief only says `AAA-GG-SSSS`, so a test value like `999-99-9999` is not caught.

**Answer.** SSNs have published rules about which numbers are never issued, so skipping them
removes false alarms. Emails have no such rule, so any email-shaped text is matched.

**Add.** Say it in one line: "I follow a format rule where one exists, and I match loosely
where none does." Be ready for: "a fake-looking number can still be a typo or a real number with
one digit off." The cost of the rule is a possible miss, and it is documented in `docs/ssn.md`.

## 2. Why fail open when the scanner crashes? Can someone crash it on purpose?

**Answer.** The brief asks for it. Blocking everything on a crash would stop developers from
working, so they would switch the tool off.

**Add.** A crash is logged as `inspection_error` with the exception class name only, and
production alerts on it, because fail open means a crashing scanner forwards everything.

**Checked in the code.** 13 hostile inputs (very deep JSON, huge numbers, NaN, a broken Unicode
escape, bad UTF-8, duplicate keys, empty and half-written bodies) either scanned fine or got a
clean 400. JSON that cannot be fully inspected is rejected before it can reach the fail-open
path, so a crash cannot be used to leak data.

## 3. Large bodies: freezing, and what to do with oversized requests

**Finding.** The regexes are linear, but `re` holds the GIL, so `asyncio.to_thread` does not keep
the event loop free during one long scan. A 10 MiB body shaped like `a@a.a.a.a…` took 1.3 s and
froze the whole proxy for that time. A normal 10 MiB body freezes it for about 0.15 s.

**Decision (Yan).** Over the size limit, pass the request through unscanned and log an error
saying it was skipped for size. This follows the brief's fail-open rule and keeps the proxy fast.
The change is on this branch (`on_oversize: pass`, the default; `reject` keeps the 413). It
covers a declared length, a chunked body and a gzip that expands too far.

**gzip shortcut.** The last 4 bytes of a gzip stream hold the original size, so a body that
claims more than the limit is skipped without unzipping. The sender controls that field, so it is
a limitation, and it is documented in SOLUTION.md.

**The trade-off to say out loud.** Anyone who can make a body bigger than the limit bypasses the
scan. That is why each skip is logged as an error and should raise an alert.

**Decision (Yan): two lanes.** Small bodies are scanned in the proxy. Big bodies or attachments
go to a separate process (a Python process pool first, a worker service later), so a slow scan
cannot freeze the proxy. Use it only above a size threshold, set from a benchmark, with a timeout.
It is recorded in SOLUTION.md as a design decision, not built.

**Production.** Send big bodies to a separate scanner service (a worker pod with a queue and a
timeout), or scan as a stream in overlapping pieces. The overlap must be at least as long as the
longest match, or a secret split across two pieces is missed. For JSON, cut only at safe points.
Keep a hard cap on the total size either way.

**Chunks, simply.** A chunked body does not say its size up front. The proxy counts as it reads.
After a redaction the size changes, so the proxy buffers, scans, then sends one body with the
right `Content-Length`. That is the simplest and safest way, and its cost is memory.

## 4. Why does a block stick to the whole conversation?

**Answer (Yan).** The client resends the whole history with every message, so the blocked
message keeps coming back. The fix today is to ask the user to clear the conversation (in Claude
Code: `/clear`) or log in again.

**What the user sees.** Claude Code shows `API Error: 403 Blocked by the DLP proxy: the request
contains email, ssn. Your login is fine. Remove the data and clear the conversation…`. It names
types only, never values. Claude Code adds "Please run /login" to any 403, which the message
answers by saying the login is fine.

**Production.** Redact the sensitive text in the old message, in place, and block only the new
one. Do not delete a message: tool calls and their results must stay paired or the API rejects
the request.

## 5. Are 214 tests too many?

**Concern (Yan).** 214 tests for about 1,300 lines of code looks like over-engineering. It
should be about 20 to 40 acceptance tests.

**Answer.** The tests are in layers, and the layer that proves the brief is small. They are now
tagged with pytest markers, set by file in `tests/conftest.py` so the locked tests are untouched:

| Marker | Tests | What it is |
|---|---|---|
| `acceptance` | 25 | End to end through the proxy. **These prove the brief** (`pytest -m acceptance`) |
| `security` | 18 | One per failure mode: fail open, gzip bomb, smuggling, log hygiene, shutdown |
| `protocol` | 18 | Timeouts, headers, Content-Type |
| `unit` | 125 | Detectors, scanner, policy, config |
| `perf` | 1 | Event loop stays responsive |
| `builder` | 27 | Extra tests added during the build |

Say: "These 25 prove the brief. The rest is regression safety." Be ready to name the five or six
that matter most: fail open, gzip bomb, request smuggling, no values in logs, Ctrl+C shutdown,
and the SSN edge cases. Also be ready for "which parts did the agents write that you cannot
explain?" and pick one module to walk through.

## 6. The CA key on disk

**Challenge.** The proxy creates its own certificate authority and saves the key as a file.
Whoever gets it can read all HTTPS traffic to the AI hosts from that machine. On Windows the file
is only made read-only, not owner-only.

**Answer (Yan).** Keep it in a protected folder that only the system account can read. In
production, keep it in a secrets service such as HashiCorp Vault.

**Add.** In production the key should not sit on disk at all: use the OS key store, a vault or a
hardware module, with a different CA on each device, so one stolen key exposes one machine. The CA
is trusted only in the client being inspected (`NODE_EXTRA_CA_CERTS`), never in the system store,
and TLS verification stays on.

## 7. Why only two hosts, and what stops traffic going around the proxy?

**Answer (Yan).** For this exercise the hosts are listed in the config. In production the list
could use patterns for domains, so adding a provider is a config change, not a code change.

**Bypass.** Today the tool relies on a proxy setting, and a developer can unset it. Yan's idea:
point the AI hostnames at the proxy in the DNS server, so traffic cannot leave without it.

**Add.** A developer can still use an IP address or their own DNS (for example encrypted DNS in
the browser). So use layers: DNS, a firewall rule that blocks AI traffic that does not come
through the proxy, and an agent at the OS level on the device (a WFP driver on Windows, a Network
Extension on macOS). Manage the host list centrally so security owns it.

## 8. A thousand developers at once: memory and load

**Challenge.** The scan holds the whole body in memory, so many big requests at once fill it.

**Answer (Yan).** First a rate limiter so the service does not crash. Second, scale out behind a
load balancer.

**Add.** There are two different limits: requests per second per user, and total bytes of bodies
in flight. A rate limit alone does not stop ten users each sending one huge body. So also cap the
bodies in flight and the big scans running at once per instance, and answer `503 try again`
instead of crashing. Use a process pool for big scans (`re` and `json` hold the GIL).

**Measure.** Memory use, request wait time, event-loop lag, the count of `inspection_error` and
`oversize_skipped` events, and p50 and p99 latency per body size.

## Still open

- Walk through one module (for example `app/http1.py`) in your own words.
- Say the fail-open answer back with the reason, the alert and the oversize trade-off.
