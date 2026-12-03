STATUS: READY

# Build: proxy (version 2, round 1)

## What was built

Change request feedback-2.md, Part A (FR-20 and FR-21). Part B only touches documents, which the
spec writer handles. The diff touches only `app/http1.py` and `app/scan.py`:

- `app/http1.py` `read_body`: rejects a request with two or more `Content-Type` lines, or one
  whose media type (the part before the first `;`) contains a comma. It raises `BadRequest` (400
  `invalid_request`) next to the smuggling checks, before the encoding check, the limit check and
  `100 Continue`.
- `app/scan.py`: adds a module-level sniff `\A(?:\xef\xbb\xbf)?[ \t\r\n]*[\[{]`. `inspect_body`
  tries JSON when the body is declared JSON or matches the sniff. The charset 400 applies only to
  declared JSON. The fallback rules are the same for both paths: a decode error falls back to a
  text scan, and RecursionError or ValueError gives 400. The docstring and comments now point at
  A7 rows 15-17 instead of "A7 deviation".

No new module, config key or dependency. `tests/builder/` is unchanged: the locked tests reach
every new path.

## Where each invariant and failure mode is handled

- FM-19 (JSON labelled as text, or with no label): `app/scan.py:123` (sniff), using
  `_JSON_SNIFF` at `app/scan.py:15`.
- FM-20 (repeated or comma-joined Content-Type): `app/http1.py:168-172`.
- FM-21 (text that starts with `{` or `[`): `app/scan.py:129-130`. A decode error falls back to a
  text scan.
- Scenario 49 (sniffed JSON nested too deep): `app/scan.py:131-134` raises `BadRequest`.
- Scenario 50 (charset 400 for declared JSON only): `app/scan.py:124-126`.
- Invariant "at most one Content-Type reaches the scan and upstream": `read_body`
  (`app/http1.py:168`) runs before `_forward` for every non-CONNECT request.

## Decisions and trade-offs

- The comma check splits on the first `;`, so `text/plain; foo="a,b"` is still forwarded
  (scenario 46).
- A sniffed body with no findings comes back as the same bytes object, so it is forwarded byte for
  byte (scenario 45).

## Local check results

- `tests/test_content_type.py` + `tests/test_scan.py`: 31 passed (1.1 s).
- `tests/test_integration.py` + `tests/test_risks.py`: 43 passed (12.3 s).
- Gate-style `ruff check --select E,F,W,B,UP,SIM ...`: all checks passed. `mypy --strict app tests`:
  no issues.
- Note: a plain `uv run ruff check .` on this machine reports 2 BLE001 findings in
  `app/server.py`. That file is unchanged and those lines predate this round. They come from a
  wider ruleset than the gate's. I did not change them.
