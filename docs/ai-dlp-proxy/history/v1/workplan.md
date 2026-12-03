WORKPLAN: Mini AI-Traffic DLP Proxy

Turns `design.md` into tasks. Adds no scope. Section names below refer to design.md.

## Tasks

### Task: tests

Acceptance and risk tests, written first, red against an empty repo, then locked. Everything is
typed (`mypy --strict` runs on `tests/`). Use `pytest-asyncio` (auto mode) and `httpx`.

1. `tests/helpers.py`: a test CA plus a server cert for `localhost` with SAN
   `DNS:localhost, IP:127.0.0.1` (cryptography). Also an asyncio mock upstream that runs as HTTP
   and HTTPS. It records method, path, headers and raw body per request and supports a
   configurable delay, a never-answer mode and a chunked SSE mode (FM-14, FM-17). Also small raw
   socket helpers for hand-written requests.
2. `tests/conftest.py`: fixtures for the test config (Acceptance Scenarios intro values),
   `ProxyServer` started with `upstream_ssl` trusting the test CA and stopped in teardown, the mock
   servers, and a temp `ca_dir`.
3. `tests/test_detectors.py`: `test_example_*` for scenarios 1-2 and `test_edge_*` for 17-21,
   28-29 at detector level. `test_risk_detector_backtracking` covers FM-12.
4. `tests/test_scan.py` and `tests/test_policy.py`: `test_example_*` and `test_edge_*` for
   scenarios 8-9, 26-31 at `inspect_body` level, plus `mask()` formats and `decide()` precedence
   for every action combination.
5. `tests/test_config.py`: `test_api_config_*` for scenario 25 (`main([...])` returns 2 and the
   stderr line) and scenario 15 (`--print-ca-path`).
6. `tests/test_integration.py`: `test_api_*` through the proxy to the mock for scenarios 3-7,
   10-14, 16, 22-24, 32-34.
7. `tests/test_risks.py`: one `test_risk_*` per failure mode FM-1..FM-18 (FM-12 lives in
   test_detectors.py), named `test_risk_fm<N>_<slug>`.
8. `tests/test_perf.py`: `test_perf_event_loop_responsive_during_large_scan` (Performance SLA).
9. `tests.md` in the job folder: STATUS line and the map from test to FR/FM.

The suite budget is under 60 s (Performance SLA). No `skip`/`xfail`.

### Task: proxy

Build order. Each step names the design.md section it implements.

1. Project setup: `pyproject.toml` (deps and dev deps, `[project.scripts]`, build backend packaging
   `app`, pytest `asyncio_mode = "auto"`, ruff line length 100), `uv.lock`, `app/__init__.py`
   (Contract, layout conventions).
2. `app/config.py`: pydantic model, `load_config`, `ConfigError`, `DATA_DIR` default for `ca_dir`,
   `ai_hosts` validation (API Contract, Config file; FR-10, NFR-6).
3. `app/detectors.py`: `Match`, `find_emails`, `find_ssns`, `DETECTORS`, with the exact patterns
   from Detector patterns. The module docstring holds the email trade-offs (FR-5, FR-6, FM-12).
4. `app/scan.py`: `inspect_body`, `mask`, JSON or text selection, recursive key and value
   redaction, overlap rule, `surrogateescape`, the text fallback of A7. It returns the input
   object when nothing changed (Body handling; FR-8, FM-18, scenarios 26-31).
5. `app/policy.py`: `decide` (FR-10).
6. `app/logs.py`: logger `dlp_proxy` and JSON-line helpers that accept only safe fields
   (Log lines; FR-12, FM-8).
7. `app/http1.py`: head parsing with the 64 KiB limit (FM-11), body reading for Content-Length,
   chunked and gzip/deflate under the limit (FM-2, FM-3, FM-4, FM-16), smuggling checks (FM-10),
   `Expect: 100-continue`, upstream header building (FM-15, scenario 32), and response relay with
   streaming (FM-17).
8. `app/mitm.py`: `CertAuthority.load_or_create` (key file 0600, mismatch is an error),
   `server_context` cache with no await between check and insert. The extensions come from
   Constraints (FR-4, FM-13, Data Model).
9. `app/server.py`: `ProxyServer` with start, port, ca, active_connections, serve_forever, stop.
   It also covers plain HTTP forwarding, CONNECT with tunnel or MITM, the pipeline
   (read, then scan inline or in `asyncio.to_thread` at 64 KiB and up, then decide, then
   forward), fail-open (FM-1), 502 paths (FM-5, FM-6), client TLS failure (FM-7), idle timeouts,
   error envelope responses (Proxy responses), and graceful stop (FM-14).
10. `app/main.py`: `main(argv) -> int` with `--config` and `--print-ca-path`, exit 2 on
    `ConfigError`, and `KeyboardInterrupt` handled as a clean stop with exit 0. It also holds the
    ASGI gate shim `app` (A2, Gate shim).
11. `config.yaml` sample, `scripts/claude-via-proxy.ps1`, `scripts/claude-via-proxy.sh`
    (Deployment; FR-18).
12. `docs/ssn.md` (FR-19): what an SSN is, the AAA-GG-SSSS structure, the invalid numbers and why
    (000/666/9xx area, 00 group, 0000 serial, and the 2011 randomization), the link
    https://www.ssa.gov/employer/randomization.html, and a statement that the detector checks
    format and these rules only and cannot know whether a number was issued.

Not in this task: README.md. The explainer writes it at the report stage from design.md, using
the email trade-offs, the Claude Code demo and "what we would build next" from Scaling and plan.md
Skipped.

## File ownership

| Path or folder | Owning task |
|---|---|
| `tests/` (except `tests/builder/`) | tests |
| `docs/ai-dlp-proxy/tests.md` | tests |
| `tests/builder/` | proxy |
| `pyproject.toml`, `uv.lock` | proxy |
| `app/` | proxy |
| `config.yaml` | proxy |
| `scripts/` | proxy |
| `docs/ssn.md` | proxy |
| `.gitignore` (already ignores `data/`; edit only if needed) | proxy |
| `README.md`, `AGENTS.md`, `CLAUDE.md` | spec writer / explainer (not builders) |
| `docs/ai-dlp-proxy/` (other files) | factory agents (spec, review, report) |

No Dockerfile, no `docker-compose.yml`, no `k8s/` (DEPLOY local).

## Interfaces

- tests → proxy: the Python interfaces in design.md "API Contract, Python interfaces": `Config`,
  `load_config`, `ConfigError`, `Match`, `find_emails`, `find_ssns`, `DETECTORS`, `ScanOutcome`,
  `inspect_body`, `mask`, `decide`, `CertAuthority`, `ProxyServer(config, upstream_ssl=...)`,
  `main(argv)`. Monkeypatch point: `app.scan.inspect_body`, looked up at call time by the server.
- Wire contract: the error envelope, status codes and messages in "Proxy responses". The log line
  JSON with logger `dlp_proxy` in "Log lines".
- Config keys and defaults: "Config file (YAML)". `listen_port: 0` gives a free port, read back via
  `ProxyServer.port`.
- Environment: `DATA_DIR` (default `data`) sets the default `ca_dir`. The demo uses
  `HTTPS_PROXY` and `NODE_EXTRA_CA_CERTS`.
- Ports: proxy 3636 by default. Tests use 0. The gate shim uses whatever port the gate passes to
  uvicorn.
- Dev dependencies the tests rely on (proxy owns `pyproject.toml`): `pytest`, `pytest-asyncio`,
  `httpx`, `cryptography`, `types-PyYAML`, `uvicorn`, `ruff`, `mypy`.

## Order

1. tests: written first against design.md, shown to fail (red phase), then hash-locked.
2. proxy: builds against design.md and the locked tests. There is one service, so nothing runs in
   parallel. Steps 2-6 (pure functions) come before 7-10 (I/O). The builder may add its own tests
   in `tests/builder/`.
3. Gate, then review, then report (the explainer writes README.md, AGENTS.md and CLAUDE.md).

## Done criteria

tests:
- Every `FM-n` (1-18) has exactly one `test_risk_fm<N>_*`. Prefixes `test_example_`, `test_edge_`,
  `test_api_`, `test_risk_` and `test_perf_` are all present.
- `ruff check` passes on `tests/`. There are no forbidden patterns. The suite fails with no `app/`
  (red phase).

proxy:
- All locked tests pass: `test_example_*`, `test_edge_*`, `test_api_*`, `test_risk_fm1..fm18_*`,
  `test_perf_event_loop_responsive_during_large_scan`. The suite runs under 60 s.
- Gate steps pass: `uv sync`, `ruff check` (E,F,W,B,UP,SIM, line length 100), `mypy --strict app
  tests`, `pytest`, smoke boot (`uvicorn app.main:app` gives `GET /healthz` 200), contract fuzz on
  `/openapi.json` with no 5xx.
- `uv run dlp-proxy --config config.yaml` starts and listens on 127.0.0.1:3636, and Ctrl+C exits 0.
  A config missing `ssn` exits 2.
- `docs/ssn.md` exists with the SSA link. Both demo scripts exist.
