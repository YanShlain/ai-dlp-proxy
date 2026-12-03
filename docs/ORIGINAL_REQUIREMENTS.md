# Mini AI-Traffic DLP Proxy 

Build a mini version of the Prompt Security endpoint agent: a Python proxy that intercepts traffic to AI services and stops email addresses and US Social Security Numbers before they leave the machine. We value clean, correct code over covering every feature. If you leave something out, tell us how you'd build it. 

## Requirements

1. **Proxy**. Listen on a configurable port (default 127.0.0.1:3636 ). 
Forward plain HTTP requests. For HTTPS CONNECT , perform a TLS man-in-the-middle for hosts on a configurable AI-hosts list and tunnel all other hosts untouched. Handle concurrent clients.

2. **Detection**. One function per type, returning type, offsets and value. Email: a practical pattern; explain the trade-offs. SSN: AAA-GG-SSSS . Stay fast on multi MB bodies without blocking the event loop. 

3. **Bodies**. For JSON, scan string values and keep the body valid JSON. Otherwise treat it as UTF-8 text. Fix Content-Length after changes. Forward chunked bodies correctly. 

4. **Policy**. A config file sets redact (replace with \[REDACTED\_EMAIL\] and forward), block (return 403 with the data types found, never the values) or log per type. block beats redact , and redact beats log . 

5. **Security**. Never log sensitive values, only type, count, host and a masked hint. Fail open: if your inspection code crashes, forward the original request and log the error. Close failed upstream handshakes cleanly, and shut down cleanly on Ctrl+C. 

6. **Tests**. pytest unit tests for the detectors, plus one integration test through the proxy to the mock server. 

7. **Test with Claude Code.** Run Claude Code through your proxy ( HTTPS\_PROXY , and NODE\_EXTRA\_CA\_CERTS set to your CA) and show that a prompt with a fake email and SSN gets redacted or blocked. Do not disable Claude Code SSL verification when connecting to the proxy.
