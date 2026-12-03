#!/usr/bin/env python3
"""Code-factory deterministic gate.

Modes (run from the workspace root):
  checks.py <job>              Gate one job at stage "gate". Writes docs/<job>/rounds/N/checks.md
                               (and the full log in factory/jobs/<job>/). Exit 0 PASS, 1 FAIL,
                               2 BLOCKED (approved docs changed, or no browser for the e2e tests;
                               no checks.md is written).
  checks.py --package <job>    Optional container check at stage "package": docker compose up --wait,
                               then down; plus kubectl apply + wait when the job asked for
                               Kubernetes. Writes rounds/N/package.md. Exit 0 PASS, 1 FAIL,
                               2 BLOCKED (environment problem, e.g. Docker not running).
  checks.py --hook [service]   Builder Stop hook: reads hook JSON on stdin, checks the job at
                               stage "build" (only the named service, if given) and exits 2 with
                               the failure on stderr so the builder keeps working.
  checks.py --guard <type>     Builder PreToolUse hook for Edit/Write: exits 2 when the file isn't
                               this builder's to change.
  checks.py --agent-hook       The same two hooks from .claude/settings.json (PreToolUse and
                               SubagentStop): picks the builder from the hook's agent_type and
                               does nothing for other agents or the main session.
  checks.py                    Legacy whole-project mode (ruff, mypy, pytest on src/ + tests/).

Gate steps: files exist, test lock, forbidden patterns, then per service:
  python: uv sync, ruff, mypy --strict app tests, pytest, smoke boot (GET /healthz), contract fuzz
          (schemathesis against /openapi.json: no 5xx, no hang)
  react:  npm ci|install, npm run typecheck, npm test, npm run build
and, for a fullstack job, the browser tests against all services running together.

Existing-repo jobs (layout "existing") keep the repo's own toolchain: per service, the gate runs
the steps declared in docs/<job>/checks.json (locked with the tests) from the service's folder,
plus its optional smoke boot; only suppressions added by the job count as forbidden.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402  (scripts folder on sys.path first)
    CHECKS_FILE,
    CONFIG,
    SCRIPTS,
    changed_docs,
    code_files,
    code_root,
    docs_dir,
    e2e_files,
    forbidden_hits,
    is_existing,
    is_test_file,
    load_job,
    manifest,
    manifest_sha,
    owner,
    pick_python,
    round_dir,
    services,
    source_sha,
    state_dir,
    svc_dir,
    tests_sha,
    write_file_list,
)

ENV = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
       "UV_NO_PROGRESS": "1", "CI": "1", "NO_COLOR": "1", "FORCE_COLOR": "0"}
Step = tuple[str, bool, str]
TIMES: dict[str, float] = {}  # step name -> seconds, for checks.md
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")  # colour codes some tools print even with NO_COLOR


def tool(name: str) -> str:
    """Full path of a CLI (npm is npm.cmd on Windows)."""
    return shutil.which(name) or name


def timed(name: str, code: int, out: str, started: float) -> Step:
    secs = time.monotonic() - started
    if secs >= 1:
        TIMES[name] = secs
    return name, code == 0, out


def run(cmd: list[str], cwd: Path, timeout: int | None = None,
        env: dict[str, str] | None = None) -> tuple[int, str]:
    try:
        res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                             errors="replace", env={**ENV, **(env or {})},
                             timeout=timeout or CONFIG["step_timeout_seconds"])
        return res.returncode, ANSI.sub("", res.stdout + res.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, f"TIMEOUT after {timeout}s (an infinite loop, a hang, or work far above the SLA)"
    except FileNotFoundError as e:
        return 127, f"command not found: {e}"


def tail(text: str, n: int = 60) -> str:
    return "\n".join(text.splitlines()[-n:])


# ---------------------------------------------------------------- gate steps

def common_steps(root: Path, job: dict[str, Any], steps: list[Step], only: str | None = None) -> bool:
    def step(name: str, ok: bool, out: str = "") -> bool:
        steps.append((name, ok, out))
        return ok

    locked = job.get("tests_sha", "")
    same = bool(locked) and tests_sha(root, job) == locked
    if not step("test lock", same, "" if same else
                "The acceptance tests differ from the locked version. Restore them; only cf-test-writer may "
                "change tests (raise a DISPUTE in your build file instead)."):
        return False
    hits = forbidden_hits(root, job)
    if only:  # a parallel builder is only responsible for its own service folder
        hits = [h for h in hits if owner(root, job, root / h.split(": ", 1)[0]) == only]
    return step("forbidden patterns", not hits, "\n".join(hits))


def python_service_steps(root: Path, job: dict[str, Any], svc_dir: Path, label: str) -> list[Step]:
    steps: list[Step] = []
    uv = tool("uv")
    cache = state_dir(root, job["id"]) / ".mypy_cache"
    for name, cmd, timeout in (
        ("uv sync", [uv, "sync", "--quiet"], None),
        ("ruff", [uv, "run", "--quiet", "ruff", "check", "--no-cache", "--select", CONFIG["ruff_select"],
                  "--line-length", str(CONFIG["ruff_line_length"]),
                  "--extend-exclude", ".claude,factory", "."], None),  # a root service holds the factory too
        ("mypy --strict", [uv, "run", "--quiet", "mypy", "--strict", "--cache-dir", str(cache), "app", "tests"], None),
        ("pytest", [uv, "run", "--quiet", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", "--durations=5"],
         CONFIG["pytest_timeout_seconds"]),
    ):
        started = time.monotonic()
        code, out = run(cmd, svc_dir, timeout)
        steps.append(timed(f"{label}: {name}", code, out, started))
        if code != 0:
            break
    return steps


def react_service_steps(svc_dir: Path, label: str) -> list[Step]:
    steps: list[Step] = []
    npm = tool("npm")
    install = [npm, "ci", "--no-audit", "--no-fund"] if (svc_dir / "package-lock.json").exists() \
        else [npm, "install", "--no-audit", "--no-fund"]
    for name, cmd in (("npm install", install), ("typecheck", [npm, "run", "typecheck"]),
                      ("test", [npm, "test"]), ("build", [npm, "run", "build"])):
        started = time.monotonic()
        code, out = run(cmd, svc_dir)
        steps.append(timed(f"{label}: {name}", code, out, started))
        if code != 0:
            break
    return steps


def declared(root: Path, job: dict[str, Any], svc: dict[str, str]) -> dict[str, Any]:
    """Existing repo: this service's entry in docs/<job>/checks.json (validated by job.py at spec)."""
    data = json.loads((docs_dir(root, job["id"]) / CHECKS_FILE).read_text(encoding="utf-8"))
    cfg: dict[str, Any] = data["services"][svc["name"]]
    return cfg


def resolve_cmd(cmd: list[str], port: int | None = None) -> list[str]:
    out = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]
    return [a.replace("{port}", str(port)) for a in out] if port is not None else out


def declared_steps(root: Path, job: dict[str, Any], svc: dict[str, str], d: Path) -> list[Step]:
    steps: list[Step] = []
    for st in declared(root, job, svc)["steps"]:
        started = time.monotonic()
        code, out = run(resolve_cmd(st["cmd"]), d, st.get("timeout"), st.get("env"))
        steps.append(timed(f"{svc['name']}: {st['name']}", code, out, started))
        if code != 0:
            break
    return steps


def service_steps(root: Path, job: dict[str, Any], svc: dict[str, str]) -> list[Step]:
    d = svc_dir(root, job, svc)
    if is_existing(job):
        if not d.is_dir():
            return [(f"{svc['name']}: folder exists", False, f"missing: {d}")]
        return declared_steps(root, job, svc, d)
    need = {"python": ["pyproject.toml", "app/main.py"], "react": ["package.json"]}[svc["type"]]
    missing = [f"{svc['name']}/{f}" for f in need if not (d / f).exists()]
    if missing:
        return [(f"{svc['name']}: files exist", False, f"missing: {missing}")]
    if svc["type"] == "react":
        return react_service_steps(d, svc["name"])
    steps = python_service_steps(root, job, d, svc["name"])
    if all(ok for _, ok, _ in steps):  # part of the service's own checks: the builder's hook runs it too
        steps += smoke_boot(root, job, svc, fuzz=True)
    return steps


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def kill_tree(proc: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def smoke_boot(root: Path, job: dict[str, Any], svc: dict[str, str], fuzz: bool = False) -> list[Step]:
    """Start the service with empty storage and call its health path; with fuzz, then attack its
    OpenAPI contract with generated requests while it runs."""
    d = svc_dir(root, job, svc)
    port = free_port()
    cmd = [tool("uv"), "run", "--quiet", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)]
    path, env = "/healthz", ENV
    if is_existing(job):  # the repo's own start command and health path, from checks.json
        smoke = declared(root, job, svc)["smoke"]
        cmd, path, env = resolve_cmd(smoke["cmd"], port), smoke["path"], {**ENV, **smoke.get("env", {})}
    name = f"{svc['name']}: smoke boot"
    # ignore_cleanup_errors: Windows may still hold a database file open right after the kill
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        log = Path(tmp) / "server.log"
        (Path(tmp) / "data").mkdir()
        with log.open("wb") as out:
            proc = subprocess.Popen(cmd, cwd=d, env={**env, "DATA_DIR": str(Path(tmp) / "data")},
                                    stdout=out, stderr=subprocess.STDOUT)
        try:
            detail = wait_healthy(f"http://127.0.0.1:{port}{path}", proc)
            if detail:
                return [(name, False, f"`{' '.join(cmd)}` did not answer GET {path} with 200 within "
                         f"{CONFIG['smoke_timeout_seconds']}s: {detail}\n--- server log\n{read_tail(log, 20)}")]
            steps: list[Step] = [(name, True, f"GET {path} -> 200 on port {port}")]
            if fuzz:
                steps.append(fuzz_step(svc, port, Path(tmp), log))
            return steps
        finally:
            kill_tree(proc)


def read_tail(path: Path, n: int) -> str:
    return tail(path.read_text(encoding="utf-8", errors="replace"), n) if path.exists() else ""


def wait_healthy(url: str, proc: subprocess.Popen[bytes]) -> str:
    """'' once url answers 200, else why not."""
    deadline = time.monotonic() + CONFIG["smoke_timeout_seconds"]
    detail = "no response"
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return f"server exited with code {proc.returncode}"
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return ""
                detail = f"GET {url} -> {r.status}"
        except OSError as e:
            detail = str(e)
        time.sleep(0.5)
    return detail


def uv_fuzz() -> list[str]:
    """uv run with the pinned contract fuzzer, outside any project."""
    return [tool("uv"), "run", "--quiet", "--no-project", "--with", CONFIG["fuzz_package"], "schemathesis"]


def fuzz_step(svc: dict[str, str], port: int, tmp: Path, log: Path) -> Step:
    """Schemathesis reads the running app's /openapi.json and sends generated requests (edge values,
    wrong types, odd encodings, sequences of calls). Any 5xx or a request slower than the timeout fails.
    The seed is fixed, so every round sends the same requests."""
    name = f"{svc['name']}: contract fuzz"
    work = tmp / "fuzz"  # schemathesis keeps its example database in the working folder
    work.mkdir()
    started = time.monotonic()
    code, out = run([*uv_fuzz(), "run", f"http://127.0.0.1:{port}/openapi.json", "--checks", "not_a_server_error",
                     "--max-examples", str(CONFIG["fuzz_examples"]), "--seed", "1", "--workers", "2",
                     "--request-timeout", str(CONFIG["fuzz_request_timeout_seconds"]), "--max-failures", "3"],
                    work, CONFIG["fuzz_timeout_seconds"])
    if code != 0:
        found = re.search(r"^=+ (ERRORS|FAILURES) =+$", out, re.M)
        report = out[found.start():] if found else out  # skip the progress output before it
        details, _, summary = report.partition("SUMMARY ====")  # keep checks.md's excerpt on the details
        report = re.sub(r"Need more help\?\n.*\n", "", details).rstrip("= \n") + "\n" + tail(summary, 1)
        server = [ln for ln in read_tail(log, 400).splitlines() if not ln.startswith("INFO:")]
        out = ("Generated requests broke the service: a 5xx, or no answer within "
               f"{CONFIG['fuzz_request_timeout_seconds']} s. Fix the code, not the requests (reproduce them "
               "against your own server: the port below was temporary). The service must serve its OpenAPI "
               f"schema at /openapi.json.\n{report}\n--- server log, last error lines\n" + "\n".join(server[-8:]))
    return timed(name, code, out, started)


def uv_e2e() -> list[str]:
    """uv run with the pinned browser-test packages, outside any project."""
    return [tool("uv"), "run", "--quiet", "--no-project",
            *[a for pkg in CONFIG["e2e_packages"] for a in ("--with", pkg)]]


def e2e_step(root: Path, job: dict[str, Any]) -> Step:
    """Start every service for real (free ports, empty storage) and run the browser tests.

    Every service gets <SERVICE>_URL for each service and DATA_DIR, an empty temporary folder.
    """
    name = "e2e: pytest in a real browser"
    svcs = services(job)
    urls = {s["name"]: f"http://127.0.0.1:{free_port()}" for s in svcs}
    env = {**ENV, **{f"{n.upper().replace('-', '_')}_URL": u for n, u in urls.items()}}
    shots = round_dir(root, job) / "e2e"
    web = next(s["name"] for s in svcs if s["type"] == "react")
    procs: list[subprocess.Popen[bytes]] = []
    # ignore_cleanup_errors: Windows may still hold a database file open right after the kill
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        logs = {s["name"]: Path(tmp) / f"{s['name']}.log" for s in svcs}

        def fail(why: str) -> Step:
            server = "\n".join(f"--- {n} log\n{tail(p.read_text(encoding='utf-8', errors='replace'), 12)}"
                               for n, p in logs.items() if p.exists())
            return name, False, f"{server}\n--- result\n{why}"

        try:
            for s in svcs:
                port = urls[s["name"]].rsplit(":", 1)[1]
                where = ["--host", "127.0.0.1", "--port", port]
                cmd = [tool("uv"), "run", "--quiet", "uvicorn", "app.main:app", *where] if s["type"] == "python" \
                    else [tool("node"), "node_modules/vite/bin/vite.js", "preview", *where, "--strictPort"]
                data = Path(tmp) / "data" / s["name"]
                data.mkdir(parents=True)
                with logs[s["name"]].open("wb") as log:
                    procs.append(subprocess.Popen(cmd, cwd=svc_dir(root, job, s), stdout=log,
                                                  stderr=subprocess.STDOUT, env={**env, "DATA_DIR": str(data)}))
                ready = urls[s["name"]] + ("/healthz" if s["type"] == "python" else "/")
                if wait_healthy(ready, procs[-1]):
                    return fail(f"service '{s['name']}' did not answer {ready} with 200 within "
                                f"{CONFIG['smoke_timeout_seconds']}s")
            code, out = run([*uv_e2e(), "pytest", ".", "-q", "--tb=short", "-rN", "-p", "no:cacheprovider",
                             "--base-url", urls[web], "--screenshot", "on", "--output", str(shots)],
                            code_root(root, job) / "e2e", env=env)
            return (name, True, out) if code == 0 else fail(out)
        finally:
            for p in procs:
                kill_tree(p)


def passed_file(root: Path, job: dict[str, Any], svc: dict[str, str]) -> Path:
    return state_dir(root, job["id"]) / f"passed-{svc['name']}.json"


def service_key(root: Path, job: dict[str, Any], svc: dict[str, str]) -> str:
    """Everything a service's checks depend on: its own files, the locked tests and gate commands."""
    own = [p for p in code_files(root, job) if owner(root, job, p) == svc["name"]]
    return manifest_sha({**manifest(root, own), "<tests>": tests_sha(root, job),
                         "<round>": str(job["round"]), "<version>": str(job["version"])})


def checked_service(root: Path, job: dict[str, Any], svc: dict[str, str]) -> list[Step]:
    """The service's checks, or the result of a passing run in this round if nothing changed since."""
    key = service_key(root, job, svc)
    saved = passed_file(root, job, svc)
    if saved.exists():
        data = json.loads(saved.read_text(encoding="utf-8"))
        if data.get("key") == key:
            return [(f"{name} (reused: unchanged since it passed at {data['at']})", True, out)
                    for name, out in data["steps"]]
    steps = service_steps(root, job, svc)
    if steps and all(ok for _, ok, _ in steps):
        key = service_key(root, job, svc)  # after the run: a dependency sync may create a lock file
        saved.write_text(json.dumps({"key": key, "at": time.strftime("%H:%M:%S"),
                                     "steps": [(n, tail(o, 80)) for n, _, o in steps]}), encoding="utf-8")
    return steps


def gate_services(root: Path, job: dict[str, Any], only: str | None = None, smoke: bool = True) -> list[Step]:
    steps: list[Step] = []
    if not services(job):
        return [("services declared", False, "job.json has no services (intake's SERVICES line)")]
    if not common_steps(root, job, steps, only):
        return steps
    for svc in services(job):
        if only and svc["name"] != only:
            continue
        s = checked_service(root, job, svc)
        steps += s
        if not all(ok for _, ok, _ in s):
            return steps
    if smoke and not only:
        for svc in services(job):  # a new job's services boot inside their own checks (service_steps)
            if svc["type"] == "python" and is_existing(job) and "smoke" in declared(root, job, svc):
                steps += smoke_boot(root, job, svc)
                if not steps[-1][1]:
                    return steps
        if e2e_files(root, job):
            steps.append(e2e_step(root, job))
    return steps


def gate_job(root: Path, job: dict[str, Any], only: str | None = None, smoke: bool = True) -> tuple[bool, list[Step]]:
    steps = gate_services(root, job, only, smoke)
    return all(ok for _, ok, _ in steps), steps


def summary_line(out: str) -> str:
    lines = [ln for ln in out.splitlines() if re.search(r"\d+ (passed|failed|error)", ln)]
    return lines[-1].strip("= ") if lines else ""


def write_report(root: Path, job: dict[str, Any], name: str, verdict: str, steps: list[Step]) -> list[str]:
    lines = [f"{verdict}", f"ROUND: {job['round']}", f"SOURCE_SHA: {source_sha(root, job)}",
             f"TESTS_SHA: {tests_sha(root, job)}", ""]
    for step_name, passed, out in steps:
        extra = f" - {summary_line(out)}" if "pytest" in step_name and summary_line(out) else ""
        secs = f" ({TIMES[step_name]:.0f} s)" if step_name in TIMES else ""
        lines.append(f"- [{'x' if passed else ' '}] {step_name}{extra}{secs}")
    budget = CONFIG["test_budget_seconds"]
    slow = [f"{n}: {s:.0f} s" for n, s in TIMES.items() if re.search(r"pytest|: test$", n) and s > budget]
    if slow:
        lines += ["", f"## Over the test-time budget ({budget} s per test run)", *[f"- {x}" for x in slow]]
    failed = [s for s in steps if not s[1]]
    if failed:
        lines += ["", f"## Failure: {failed[0][0]}", "```", tail(failed[0][2]), "```"]
    else:
        dur = [ln.strip() for _, _, o in steps for ln in o.splitlines() if re.match(r"^\d+\.\d+s (call|setup)", ln.strip())]
        if dur:
            lines += ["", "## Slowest tests", "```", *dur[:8], "```"]
    rd = round_dir(root, job)
    rd.mkdir(parents=True, exist_ok=True)
    shots = sorted(p.relative_to(rd).as_posix() for p in rd.glob("e2e/**/*.png")) if name == "checks.md" else []
    if shots:
        lines += ["", "## Browser screenshots", *[f"- {s}" for s in shots]]
    (rd / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    log = state_dir(root, job["id"]) / f"{Path(name).stem}-round-{job['round']}.log"
    log.write_text("\n\n".join(f"===== {n} ({'ok' if p else 'FAIL'})\n{o}" for n, p, o in steps), encoding="utf-8")
    write_file_list(root, job["id"])
    return lines


def require(root: Path, job_id: str, stage: str) -> dict[str, Any]:
    job = load_job(root, job_id)
    if job is None:
        print(f"[gate] no such job: {job_id} (run from the workspace root)", file=sys.stderr)
        sys.exit(1)
    if job["stage"] != stage:
        print(f"[gate] job is at stage '{job['stage']}', not '{stage}'.", file=sys.stderr)
        sys.exit(1)
    return job


def cmd_job(job_id: str) -> None:
    root = Path.cwd().resolve()
    job = require(root, job_id, "gate")
    changed = changed_docs(root, job)
    if changed:
        print(f"[gate] BLOCKED: approved docs changed after they were locked: {changed}. Put them back with "
              f"'job.py restore {job_id}'.", file=sys.stderr)
        sys.exit(2)
    if not is_existing(job) and any(s["type"] == "python" for s in services(job)):
        code, out = run([*uv_fuzz(), "--version"], root)  # downloads it once; offline is the environment's fault
        if code != 0:
            print(f"[gate] BLOCKED: could not prepare the contract fuzzer.\n{tail(out, 20)}", file=sys.stderr)
            sys.exit(2)
    if e2e_files(root, job):  # a missing browser is the environment's fault: don't burn a build round on it
        code, out = run([*uv_e2e(), "playwright", "install", "chromium"], root)
        if code != 0:
            print(f"[gate] BLOCKED: could not prepare the browser for the e2e tests.\n{tail(out, 20)}", file=sys.stderr)
            sys.exit(2)
    ok, steps = gate_job(root, job)
    print("\n".join(write_report(root, job, "checks.md", f"GATE: {'PASS' if ok else 'FAIL'}", steps)))
    sys.exit(0 if ok else 1)


# ---------------------------------------------------------------- package (containers, once)

def cmd_package(job_id: str) -> None:
    root = Path.cwd().resolve()
    job = require(root, job_id, "package")
    sd = code_root(root, job)
    docker = tool("docker")
    steps: list[Step] = []
    code, out = run([docker, "info", "--format", "{{.ServerVersion}}"], root, 60)
    if code != 0:
        steps.append(("docker engine reachable", False,
                      "Docker engine is not reachable. Start Docker Desktop and re-run the package step.\n" + out))
        print("\n".join(write_report(root, job, "package.md", "PACKAGE: BLOCKED", steps)))
        sys.exit(2)
    compose = next((sd / n for n in ("docker-compose.yml", "compose.yaml", "compose.yml") if (sd / n).exists()), None)
    if compose is None:
        steps.append(("compose file", False, f"no docker-compose.yml in {sd}"))
    else:
        base = [docker, "compose", "-f", str(compose), "-p", job_id]
        code, out = run([*base, "up", "-d", "--build", "--wait", "--wait-timeout", "180"], sd, 900)
        steps.append(("docker compose up --build --wait", code == 0, out))
        _, ps = run([*base, "ps"], sd, 60)
        steps.append(("docker compose ps", True, ps))
        down_code, down = run([*base, "down", "-v", "--remove-orphans"], sd, 300)
        steps.append(("docker compose down", down_code == 0, down))
    if all(ok for _, ok, _ in steps) and job.get("deploy") == "k8s":
        steps += k8s_steps(root, job)
    blocked = any(name == "kubectl context" and not ok for name, ok, _ in steps)
    ok = all(s[1] for s in steps)
    verdict = "PACKAGE: PASS" if ok else "PACKAGE: BLOCKED" if blocked else "PACKAGE: FAIL"
    print("\n".join(write_report(root, job, "package.md", verdict, steps)))
    sys.exit(0 if ok else 2 if blocked else 1)


def k8s_steps(root: Path, job: dict[str, Any]) -> list[Step]:
    kubectl = tool("kubectl")
    k8s = code_root(root, job) / "k8s"
    code, out = run([kubectl, "config", "current-context"], root, 30)
    if code != 0:
        return [("kubectl context", False, "No Kubernetes context. Enable Kubernetes in Docker Desktop (or start "
                 "a local cluster) and re-run the package step.\n" + out)]
    if not k8s.exists():
        return [("k8s manifests", False, f"no k8s/ folder in {k8s.parent}")]
    ns = job["id"]
    steps: list[Step] = []
    code, out = run([kubectl, "apply", "-f", str(k8s)], root, 120)
    steps.append(("kubectl apply", code == 0, out))
    if code == 0:
        code, out = run([kubectl, "wait", "--for=condition=available", "deployment", "--all", "-n", ns,
                         "--timeout=180s"], root, 240)
        steps.append((f"deployments available in namespace {ns}", code == 0, out))
    run([kubectl, "delete", "namespace", ns, "--wait=false"], root, 60)
    return steps


# ---------------------------------------------------------------- hook

def service_from_transcript(data: dict[str, Any]) -> str | None:
    """The 'Service: <name> (' line job.py puts in a service builder's prompt."""
    for key in ("agent_transcript_path", "transcript_path"):
        path = data.get(key)
        if path and Path(path).exists():
            with open(path, encoding="utf-8", errors="replace") as f:
                m = re.search(r"Service: ([a-z][a-z0-9-]*) \(", f.read(200_000))
            if m:
                return m.group(1)
    return None


def read_hook_input() -> dict[str, Any]:
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def cmd_hook(svc_type: str | None, data: dict[str, Any] | None = None) -> None:
    if data is None:
        data = read_hook_input()
    if data.get("stop_hook_active"):
        sys.exit(0)
    root = Path(data.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()).resolve()
    jobs = [j for p in (root / str(CONFIG["state_dir"])).glob("*/job.json")
            if (j := json.loads(p.read_text(encoding="utf-8"))).get("stage") == "build"]
    if not jobs:
        sys.exit(0)
    job = max(jobs, key=lambda j: j.get("updated", ""))
    # Which service(s) this builder owns: from its prompt, else every service of its type.
    typed = [s["name"] for s in services(job) if not svc_type or s["type"] == svc_type]
    named = service_from_transcript(data)
    for name in [named] if named in typed else typed:
        build_md = docs_dir(root, job["id"]) / f"build-{name}.md"
        if build_md.exists() and build_md.read_text(encoding="utf-8").lstrip().startswith("STATUS: BLOCKED"):
            continue  # the builder is deliberately stopping to raise a dispute
        ok, steps = gate_job(root, job, only=name, smoke=False)
        if not ok:
            step_name, _, out = next(s for s in steps if not s[1])
            print(f"[code-factory gate] '{step_name}' failed for job {job['id']}. Fix the implementation "
                  f"(never the tests) and finish again.\n{tail(out, 40)}", file=sys.stderr)
            sys.exit(2)
    sys.exit(0)


# ---------------------------------------------------------------- guard

def guard_reason(root: Path, job: dict[str, Any], path: Path, svcs: list[str]) -> str | None:
    """Why a builder of one of these services may not write path (None: it may)."""
    rel = path.relative_to(root)
    if rel.parts[:2] == (".claude", "worktrees") and len(rel.parts) > 3:  # same path in the main checkout
        path = root / Path(*rel.parts[3:])
    dd, cr = docs_dir(root, job["id"]), code_root(root, job)
    if dd in path.parents:
        return None if path in [dd / f"build-{n}.md" for n in svcs] else "the approved docs are locked"
    if root / str(CONFIG["state_dir"]).split("/")[0] in path.parents:
        return "the factory's state belongs to job.py"
    mine = owner(root, job, path)
    typ = next((s["type"] for s in services(job) if s["name"] == mine), None)
    locked = path in [root / t for t in job.get("tests_files", [])] or (
        not is_existing(job) and cr / "e2e" in path.parents)
    if mine and typ:  # new test files would change the locked set too
        svc = next(s for s in services(job) if s["name"] == mine)
        locked = locked or is_test_file(path.relative_to(svc_dir(root, job, svc)), typ)
    if locked:
        return "acceptance tests are locked; raise a DISPUTE in your build file instead"
    if mine in svcs:
        return None
    if mine:
        return f"it belongs to the service '{mine}', which another builder owns"
    if is_existing(job):
        return None  # shared repo files: the workplan says who owns them, the reviewer checks it
    first_py = next(s["name"] for s in services(job) if s["type"] == "python")
    if first_py in svcs and (path == cr / "docker-compose.yml" or cr / "k8s" in path.parents
                             or path == cr / ".gitignore"):
        return None
    return "it is outside your service folder"


SHELL_WRITES = re.compile(
    r"\bsed\s+-i|\bperl\s+-p?i|\.write_(text|bytes)\(|\bopen\([^)]*['\"][wax]b?\+?['\"]|"
    r"\b(Set|Add|Out)-(Content|File)\b|\btee\b")
# A redirect to a file, except to /dev/null, nul or a temp folder (a background run's log).
REDIRECT = re.compile(r"(^|[^0-9&>=<])>>?\s*(?!&|/dev/null|nul\b|\$TEMP|\$TMP|\$\{?TMPDIR|/tmp/)[^\s|;&)]")
QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"|\$\(\([^)]*\)\)")


def shell_write_reason(command: str) -> str | None:
    """Edits must go through Edit/Write, where the guard can see them. Output to /dev/null or a
    temp folder is fine; a '>' inside quotes or arithmetic is not a redirect."""
    if SHELL_WRITES.search(command) or REDIRECT.search(QUOTED.sub("''", command)):
        return ("shell commands may not write files here (sed -i, redirection, write_text, tee ...). Use "
                "the Edit or Write tool; to keep command output, redirect it to /tmp or $TEMP")
    return None


def cmd_guard(svc_type: str, data: dict[str, Any] | None = None) -> None:
    if data is None:
        data = read_hook_input()
    command = data.get("tool_input", {}).get("command")
    if isinstance(command, str):
        ws = Path(data.get("cwd") or os.getcwd())
        busy = any(json.loads(j.read_text(encoding="utf-8")).get("stage") == "build"
                   for j in (ws / str(CONFIG["state_dir"])).glob("*/job.json"))
        reason = shell_write_reason(command) if busy else None
        if reason:
            print(f"[code-factory guard] Not allowed: {reason}.", file=sys.stderr)
            sys.exit(2)
        sys.exit(0)
    name = data.get("tool_input", {}).get("file_path")
    if not name:
        sys.exit(0)
    cwd = Path(data.get("cwd") or os.getcwd())
    path = (cwd / name).resolve()
    reason = None
    agents = SCRIPTS.parent.parent.parent / "agents"
    if SCRIPTS.parent in path.parents or agents in path.parents:
        reason = "the factory's own files are off limits"
    root = next((p for p in path.parents if (p / str(CONFIG["state_dir"])).is_dir()), None)
    jobs = [j for p in (root / str(CONFIG["state_dir"])).glob("*/job.json")
            if (j := json.loads(p.read_text(encoding="utf-8"))).get("stage") == "build"] if root else []
    if root and jobs and not reason:
        job = max(jobs, key=lambda j: j.get("updated", ""))
        typed = [s["name"] for s in services(job) if s["type"] == svc_type]
        # A tool hook gets the main transcript, which names every builder: read this agent's own one.
        session = str(data.get("transcript_path", "")).removesuffix(".jsonl")
        named = service_from_transcript(
            {"agent_transcript_path": f"{session}/subagents/agent-{data.get('agent_id')}.jsonl"})
        reason = guard_reason(root, job, path, [named] if named in typed else typed)
    if reason:
        print(f"[code-factory guard] Not allowed to write {path}: {reason}. Don't work around this with "
              "the shell.", file=sys.stderr)
        sys.exit(2)
    sys.exit(0)


BUILDER_TYPES = {"cf-backend-builder": "python", "cf-frontend-builder": "react"}


def cmd_agent_hook() -> None:
    """Project hooks in agent frontmatter may not run, but .claude/settings.json hooks do, for
    subagents too: route them by agent_type."""
    data = read_hook_input()
    svc_type = BUILDER_TYPES.get(str(data.get("agent_type", "")))
    if not svc_type:
        sys.exit(0)
    event = data.get("hook_event_name")
    if event == "PreToolUse":
        cmd_guard(svc_type, data)
    elif event == "SubagentStop":
        cmd_hook(svc_type, data)
    sys.exit(0)


# ---------------------------------------------------------------- legacy

def cmd_legacy() -> None:
    root = Path.cwd()
    py = pick_python(root)
    targets = [d for d in ("backend", "src", "tests") if (root / d).exists()]
    if not targets:
        print("[gate] nothing to check here. For factory jobs run: checks.py <job>")
        sys.exit(1)
    for desc, cmd in (("Ruff", [py, "-m", "ruff", "check", *targets]), ("Mypy", [py, "-m", "mypy", *targets]),
                      ("Pytest", [py, "-m", "pytest", "-q"])):
        print(f"\n[Gate Step] {desc}...")
        code = subprocess.run(cmd, cwd=root, env=ENV).returncode
        if code != 0:
            print(f"[Gate FAILED] {desc} (exit {code})")
            sys.exit(code)
    print("\nALL DETERMINISTIC GATES PASSED (exit 0)")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # tool output contains non-ASCII; Windows consoles default to cp1252
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    if args and args[0] == "--hook" and len(args) <= 2:
        cmd_hook(args[1] if len(args) == 2 else None)
    elif len(args) == 2 and args[0] == "--guard":
        cmd_guard(args[1])
    elif args == ["--agent-hook"]:
        cmd_agent_hook()
    elif len(args) == 2 and args[0] == "--package":
        cmd_package(args[1])
    elif len(args) == 1 and not args[0].startswith("-"):
        cmd_job(args[0])
    elif not args:
        cmd_legacy()
    else:
        print(__doc__)
        sys.exit(64)


if __name__ == "__main__":
    main()
