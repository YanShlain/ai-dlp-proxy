# Briefing: Mini AI-Traffic DLP Proxy (version 2)

## Architecture

- One Python asyncio process listens on 127.0.0.1:3636. It uses no web framework, and each
  client connection runs as one task.
- Plain HTTP requests are parsed, inspected and forwarded. The response streams back untouched.
- `CONNECT` to an AI host gets 200, and the proxy then acts as the TLS server with a leaf
  certificate for that host, signed by our local CA. Each request is inspected and forwarded
  over a verified TLS connection. Any other host gets a raw byte tunnel.
- Pipeline: framing checks (smuggling, and in v2 one Content-Type only), then the body is read
  and decoded within the 10 MiB limit (413 if over). Then the scan, the policy, and forwarding
  with a fresh Content-Length.
- The scan uses JSON when the header says JSON or (v2) when the body starts with `{` or `[` and
  parses. Keys and decoded values are scanned. Anything else is scanned as UTF-8 text.
- JSON that cannot be inspected safely (too deep, unencodable after redaction, the wrong charset)
  gets 400. It is never sent through a text-scan fallback.
- Bodies of 64 KiB or more are scanned in a worker thread, so the event loop stays responsive.

## Three riskiest failure modes

1. **Content-Type bypass (the v2 change).** Round 7 trusted the header. JSON labelled
   `text/plain`, or sent with two Content-Type headers, was text-scanned, so `jane@x.com`
   got through even under block. Now any body that starts with `{`/`[` and parses is scanned as
   JSON, and repeated or comma-joined Content-Type gets 400 (FM-19, FM-20). The opposite risk is
   that plain text starting with `{` gets a 400. That does not happen: such text falls back to
   the text scan (FM-21).
2. **Fail-open vs fail-closed.** A crash in inspection forwards the original body, as the brief
   says, and logs only the exception class. Size, encoding and uninspectable-JSON problems are not
   crashes. They fail closed (413, 415 or 400), and `except ProxyError: raise` comes before the
   fail-open handler.
3. **Body framing and TLS.** One function builds the upstream head from the final bytes. CL+TE
   gets 400, and inflation is capped at limit + 1. Upstream TLS is always verified. Leaf certs
   carry SAN, AKI and EKU so that Node and Python 3.13 accept them.

## What needs the most scrutiny in the generated code

- `app/scan.py` `inspect_body`: the one JSON-or-text decision. The sniff ORs with the media type.
  Only `JSONDecodeError`/`UnicodeDecodeError` fall back to text. The charset 400 applies to
  declared JSON only.
- `app/http1.py` `read_body`: the Content-Type check runs before any body byte and before
  `100 Continue`, and it does not reject a comma inside parameters.
- Residual risk: near-JSON (trailing garbage, a top-level string, UTF-16 labelled as text) is
  still text-scanned. A standard JSON upstream rejects such bodies.
- As before: every log call and error body (no values), and `stop()` (grace period, no leaked
  sockets).
