WORKPLAN: Mini AI-Traffic DLP Proxy

Version 2: the change request in `feedback-2.md`. Turns design.md "Changes in version 2" into
tasks and adds no scope. The round 7 code and its 169 passing tests are the starting point;
everything not listed here stays as it is. Section names below refer to design.md.

## Tasks

### Task: tests

New locked acceptance and risk tests for FR-20 and FR-21, in one new file. Existing locked files
are not edited (no existing test changes meaning; design.md "Changes in version 2"). Typed
(`mypy --strict` runs on `tests/`), `pytest-asyncio` auto mode, `httpx`, and the existing helpers
(`tests/conftest.py`: `proxies`, `mock_http`, `proxied_client`; `tests/helpers.py`:
`request_bytes`, `raw_exchange`, `assert_proxy_error`).

1. `tests/test_content_type.py` (A14). Build the escaped `@` as `bytes([92]) + b"u0040"`
   (Acceptance Scenarios intro, `ESC`).
   - `test_example_*`: scenarios 41, 42, 43 (through the proxy).
   - `test_edge_*`: scenarios 44, 45, 48 (`inspect_body` level, including `[1, 2` returning the
     same object), 49 (raises `BadRequest`), 50 (latin-1 `text/plain` is scanned, not rejected),
     46 (comma inside parameters is forwarded), 47 (GET with two Content-Type lines gets 400).
   - `test_risk_fm19_json_labelled_text_is_json_scanned`: FM-19, all four sub-cases.
   - `test_risk_fm20_repeated_content_type_rejected`: FM-20, three cases, raw sockets.
   - `test_risk_fm21_text_starting_with_brace_is_text_scanned`: FM-21, both cases.
2. Red phase: run the new file against the round 7 code. Expected red: scenarios 41, 42, 43,
   44, 47, 49, FM-19, FM-20. Expected green already: 45, 46, 48, 50, FM-21 (they guard against
   over-eager sniffing or an over-wide Content-Type check). Record the split in `tests.md`.
3. `docs/ai-dlp-proxy/tests.md`: STATUS line, map new tests to FR-20, FR-21, FM-19..FM-21 and
   scenarios 41-50, keep the existing map.

Each new test finishes in under 2 s (Performance SLA). No `skip`/`xfail`.

### Task: proxy

Build order. Each step names the design.md section and FM it implements.

1. `app/http1.py` `read_body`: add the Content-Type check next to the smuggling checks, before
   the encoding check, the limit check and `100 Continue`: `len(req.values("content-type")) > 1`
   or a comma in the part of the single value before its first `;` raises `BadRequest`
   (Body handling, A13; FR-21, FM-20, scenarios 46, 47). Comment it as a FR-21 check.
2. `app/scan.py`: add a module-level compiled sniff pattern
   `re.compile(rb"\A(?:\xef\xbb\xbf)?[ \t\r\n]*[\[{]")` and change the decision in
   `inspect_body` so JSON is tried when `_is_json(content_type)` or the sniff matches. Keep the
   charset 400 inside the declared-JSON branch only, and keep the existing exception split
   (`JSONDecodeError`/`UnicodeDecodeError` fall back to text; `RecursionError`/`ValueError` give
   `BadRequest`) for both paths (Body handling, A12; FR-20, FM-19, FM-21, scenarios 44, 45, 48,
   49, 50). Update the docstring and the two "(A7 deviation)" comments to point at A7 rows 15-17
   (the behaviour is now the design, not a deviation).
3. No change to `app/server.py`, `app/config.py`, `config.yaml`, `pyproject.toml` or the other
   modules. No new module.
4. Optional builder extras in `tests/builder/` only if a path is not reached by the locked tests.

Not in this task: README.md, AGENTS.md, CLAUDE.md (explainer at the report stage closes the
"Known non-blocking gap" text there).

## File ownership

| Path or folder | Owning task |
|---|---|
| `tests/test_content_type.py` (new) | tests |
| `tests/` other files (except `tests/builder/`): locked, unchanged in v2 | tests |
| `docs/ai-dlp-proxy/tests.md` | tests |
| `app/scan.py` | proxy |
| `app/http1.py` | proxy |
| `tests/builder/` | proxy |
| `app/` other modules, `pyproject.toml`, `uv.lock`, `config.yaml`, `scripts/`, `docs/ssn.md` (no change expected) | proxy |
| `README.md`, `AGENTS.md`, `CLAUDE.md` | spec writer / explainer (not builders) |
| `docs/ai-dlp-proxy/` (other files) | factory agents (spec, review, report) |

No Dockerfile, no `docker-compose.yml`, no `k8s/` (DEPLOY local).

## Interfaces

- tests → proxy: `app.scan.inspect_body(body, content_type, redact_types) -> ScanOutcome`,
  raising `app.http1.BadRequest` (API Contract, Python interfaces). Its signature does not change.
- Wire contract: 400 `invalid_request` / `Malformed request` in the standard envelope with
  `Connection: close` for FR-21 (Proxy responses). 403 `blocked_by_dlp` with `data_types` for
  FM-19. The mock's recorded requests prove "nothing upstream".
- Forwarded headers: the single Content-Type is forwarded unchanged; `Content-Length` equals the
  bytes sent (Body handling).
- No new config key, environment variable or port.

## Order

1. tests: `tests/test_content_type.py` written against design.md, red phase run against the
   round 7 code (expected red/green split in Task: tests step 2), then hash-locked together with
   the existing locked files.
2. proxy: steps 1 and 2 (independent; one builder, one service, nothing runs in parallel).
3. Gate, then review, then report (explainer updates README.md, AGENTS.md, CLAUDE.md).

## Done criteria

tests:
- `tests/test_content_type.py` has `test_example_*`, `test_edge_*` and exactly one
  `test_risk_fm19_*`, `test_risk_fm20_*`, `test_risk_fm21_*`. Every FM-1..FM-21 has exactly one
  `test_risk_fm<N>_*` across the suite.
- `ruff check` and `mypy --strict` pass on `tests/`. The red phase matches the expected split.

proxy:
- All locked tests pass: the existing 169 (`test_example_*`, `test_edge_*`, `test_api_*`,
  `test_risk_fm1..fm18_*`, `test_perf_event_loop_responsive_during_large_scan`) plus every test in
  `tests/test_content_type.py` including `test_risk_fm19_*`, `test_risk_fm20_*`,
  `test_risk_fm21_*`. Existing builder tests in `tests/builder/` still pass. The suite runs in
  under 60 s.
- Gate steps pass: `uv sync`, `ruff check .`, `mypy --strict app tests`, `pytest`, smoke boot
  (`uvicorn app.main:app` gives `GET /healthz` 200), contract fuzz on `/openapi.json` with no 5xx.
- The diff touches only `app/scan.py`, `app/http1.py` and, optionally, `tests/builder/`.
