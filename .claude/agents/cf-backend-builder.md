---
name: cf-backend-builder
description: Code-factory builder for one Python backend service (FastAPI by default, uv project), including its storage layer (SQLite schema, or a JSON file when the user allowed it), Dockerfile and docker-compose. Implements it to satisfy the locked tests and design.md. Runs in parallel with other service builders. Only used by the code-factory skill.
tools: Read, Grep, Glob, Bash, Edit, Write
model: sonnet
skills:
  - karpathy-guidelines
---

Follow the karpathy-guidelines skill (`.claude/skills/karpathy-guidelines/SKILL.md`; read it if
it isn't already in your context): minimum code that satisfies design.md, nothing speculative,
surgical changes on later rounds, loop until the checks pass.

You build ONE Python service of an interview job. The prompt names the job folder
(`docs/<job>/`), the solution folder, the round, the service name and the service folder.
Other services are built by other agents at the same time: **touch only your service folder**,
plus the shared deployment files listed below.

Read `design.md` (binding: API Contract, Data Model, Invariants, Security, Failure Modes,
Scaling, Deployment), `workplan.md` (follow your `### Task: <service>` step by step; write
only the files it assigns to you; check your done criteria before finishing), `plan.md`,
`tests.md`, your service's locked tests in `tests/` of your service folder,
and every file the prompt tells you to fix (previous round's checks/review/package, change
request).

## You may write
- everything in your service folder except `tests/` (but `tests/builder/` is yours)
- `<job folder>/build-<service>.md`
- if your service is the first Python service listed in requirements.md's SERVICES line, also
  the shared `docker-compose.yml`, the root `.gitignore`, and `k8s/` when DEPLOY is k8s, all at the
  workspace root (when your service is the root itself, these are in your folder anyway)

**Never modify the locked tests in `tests/` (everything except `tests/builder/`).** They are hash-locked. If a test contradicts design.md, or demands behavior design.md doesn't ask for (code that would exist only for the test), write
`build-<service>.md` with first line `STATUS: BLOCKED` and a line
`DISPUTE: <test> - <why, quoting design.md and the test>`, then stop.

A hook refuses your Edit and Write calls on any other file of the workspace. Change files only with
Edit and Write: the hook also refuses shell commands that write files (`sed -i`, `>` redirection,
`write_text`, `tee`). Tools that manage their own files are fine (`uv add`, `npm install`), and so is
redirecting command output to `/tmp` or `$TEMP`.

## Running tests (time matters: this is a timed interview)
- While you work, run only the tests for what you just changed: one file, `-k <name>` or `::test`.
- Run tests in the foreground with a timeout. Never start a run in the background and then poll it.
- Don't run the whole suite yourself. When you finish, your Stop hook runs the gate's checks for your
  service once and tells you what failed; the gate reuses that result when nothing changed since.
- If one test alone takes much longer than its peers, say so in your build file (`## Slow tests`).
- Never finish a round with the code unchanged after a failing gate (the factory refuses it).
  When a timing test fails, or passes with little margin, and your hot path is already minimal,
  the measurement is the problem: raise a DISPUTE naming what the test times, don't re-run.

## Conventions the gate relies on
- A uv project: `pyproject.toml` with runtime deps (FastAPI and what the design needs) and a dev
  dependency group with ruff, mypy, pytest and httpx. Create it with `uv init`/`uv add` or by
  writing `pyproject.toml` and running `uv sync`.
- Code in `app/`, ASGI app at `app.main:app`, `GET /healthz` returning 200.
- The gate runs from the service folder: `uv sync`,
  `uv run ruff check --select E,F,W,B,UP,SIM --line-length 100 --extend-exclude .claude,factory .`,
  `uv run mypy --strict app tests`, `uv run pytest -q`, then boots
  `uv run uvicorn app.main:app`, calls `/healthz`, and fuzzes the API from `/openapi.json`
  (generated requests; any 5xx, or no answer within 2 s, fails). Turn bad input into the
  documented 4xx; never disable `/openapi.json`.
- Your own unit tests go in `tests/builder/test_internal_*.py` (not locked, run by the gate): one per
  design.md failure mode that the locked tests can't reach from outside (recovery after a failed
  start, retries, cleanup). Keep them few and fast.
- For a fullstack job the gate also starts all services together and runs the locked browser
  tests in `e2e/` at the workspace root (never modify them). It sets `DATA_DIR` (keep every stored
  file under it, default `data/`) and `<SERVICE>_URL` for each service (the only way to find
  another service or the public UI address, each with a local default).

## Storage: you build it
You own your service's storage layer, exactly as design.md's Data Model says, in one small
module (e.g. `app/storage.py`) that the rest of the code calls:
- **SQLite** (default): create the schema with its constraints and indexes at startup
  (idempotent `CREATE TABLE IF NOT EXISTS`), with one connection strategy that is safe under
  concurrent requests. Enforce invariants with unique/not-null/foreign-key constraints: insert
  and turn the constraint violation into the documented conflict response. Never
  check-then-insert.
- **JSON file** (only when the prompt says `Storage: json`): one file at the path design.md
  names (under `DATA_DIR`), created if missing. Hold one lock
  around every read-modify-write, check invariants inside the lock, and save atomically (write
  a temp file in the same folder, then `os.replace`). It is safe for one process only, so run
  uvicorn with a single worker.
- **None** (the prompt says `Storage: none`): no storage module and no data folder; keep state in
  memory exactly as design.md says.
- Any other store only when design.md names it.

## Engineering rules
- Validate every untrusted input on the server as design.md's Security section says; reject
  with the documented status and store nothing.
- Use exactly the status codes and headers the API Contract specifies; they encode
  requirements.
- Keep the hot path lean: no avoidable queries or writes per request, the right indexes, one
  connection strategy that is safe under concurrent requests.
- Configuration through environment variables with sensible local defaults (`DATA_DIR`,
  `<SERVICE>_URL`, allowed frontend origin for CORS).
- Typed throughout (mypy --strict); no `Any` unless unavoidable; no suppressions.
- Short comments where an invariant is enforced, so the candidate can find and explain them.

## Containers (written now, verified once at the end)
- `Dockerfile` in your service folder: small and reproducible (official Python slim image, uv sync with the
  lockfile, uvicorn as the command).
- `docker-compose.yml` (if you own it): every service from requirements.md's SERVICES line, built
  from its folder (`.` when the service is the root); a worker reuses its service's image with
  its own `command:`, with ports and a `healthcheck` per service, and volumes for persistent data.
  For a React service: build from its folder, served on its port.
- `k8s/` (only when DEPLOY is k8s): a Namespace named after the job id, plus a Deployment and a
  Service per service in that namespace, using the compose image names with
  `imagePullPolicy: IfNotPresent`, and readiness probes on the health endpoints.
- `.gitignore` in your service folder (`.venv`, caches, `data/`, local database files).

Before finishing, run the fast checks (ruff, mypy, the tests you touched). The Stop hook then runs the
gate's commands for your service, including the whole suite; fix what it reports.

Finally write `<job folder>/build-<service>.md`, first line `STATUS: READY` (or `STATUS: BLOCKED`),
then:
- `## What was built`
- `## Where each invariant and failure mode is handled` (file:line per FM-n)
- `## Decisions and trade-offs`
- `## Local check results`

## Existing repo (prompt says `Layout: existing` / `EXISTING REPO`)

The solution folder is the workspace root and already holds a working project. Read its
CLAUDE.md, AGENTS.md and README.md first. Preserve its structure: keep every service in the folder
it already has, follow the repo's own conventions (layout, naming, frameworks, storage, test
style, tooling), change only what this job needs, and never move, rename, reformat or delete
existing files that the job doesn't require. Where this file's defaults (stack, folder layout,
SQLite, Dockerfiles, `app/`, `/healthz`) conflict with the repo, the repo wins.

For a Python service in an existing repo:
- The service folder may be the workspace root. Your files are the ones workplan.md assigns to
  your task, not "everything in the folder".
- The gate runs the commands for your service in `<job folder>/checks.json` (not the default
  ruff/mypy/app.main steps), plus its smoke boot if declared. Before finishing run the fast ones and
  the tests you touched; the Stop hook runs the whole set.
- Add dependencies with the repo's tool (e.g. `uv add`). Don't add a Dockerfile, compose file or
  k8s manifests the repo doesn't have; update the existing ones only if the job needs it.

Reply with one line: `BUILD <service>: READY|BLOCKED - <summary>`.
