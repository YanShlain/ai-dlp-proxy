# Briefing: Mini AI-Traffic DLP Proxy

## Architecture

- One Python asyncio process listens on 127.0.0.1:3636. There is no web framework, and each
  client connection is one task.
- Plain HTTP requests are parsed and inspected, then forwarded to the origin. The response
  streams back untouched.
- With `CONNECT` to a host on the AI list, we answer 200 and act as the TLS server with a
  per-host leaf certificate signed by our local CA. We then inspect each request and forward it
  over a verified TLS connection. Any other host gets a raw byte tunnel.
- The pipeline reads the body (Content-Length, chunked, gzip), counted against a 10 MiB limit
  (413 if over), then scans it, applies the policy, and forwards it with a fresh Content-Length.
- Detectors are two linear regexes (email, SSN with impossible numbers excluded). JSON keys and
  values are scanned on the decoded strings, and the body is re-serialized only if something was
  redacted.
- The policy comes from a YAML file validated with pydantic. Every type must be listed or the
  proxy won't start. Block beats redact, and redact beats log.
- Bodies of 64 KiB or more are scanned in a worker thread so the event loop stays responsive.

## Three riskiest failure modes

1. **Fail-open leaks or fail-closed breaks.** If the inspection code crashes, we forward the
   original body (the brief says so) and log only the exception class. We never log `str(exc)`,
   because the message can hold the value. Size and encoding problems are not crashes: they fail
   closed (413/415/400), so nothing unscanned leaves the machine.
2. **Body framing bugs: the wrong Content-Length, smuggling, gzip bombs.** One function builds the
   upstream headers from the final bytes and removes Transfer-Encoding. CL+TE together gets 400.
   Decompression is capped at limit + 1 bytes.
3. **TLS on both sides.** The leaf certs need SAN, AKI and EKU or Node and Python 3.13 reject
   them. Upstream must always be verified, because a MITM that skips upstream verification is a
   vulnerability. A failed upstream handshake gives 502 and clean closes. Responses stream through
   unbuffered so Claude Code's SSE output still works.

## What needs the most scrutiny in the generated code

- `http1.py`: chunked parsing, limit counting during decoding, hop-by-hop removal, response relay
  framing (HEAD, 204/304, close-delimited), keep-alive state between requests.
- `scan.py`: offset handling with several and overlapping matches, the JSON key collision rule,
  and `surrogateescape` round-trip.
- Every log call and error body: no value, no `exc_info`, no request path.
- `server.py` `stop()`: tasks tracked, grace period honoured, no leaked sockets.
