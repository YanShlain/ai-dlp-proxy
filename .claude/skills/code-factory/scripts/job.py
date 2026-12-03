#!/usr/bin/env python3
"""Code-factory job state machine. The ONLY writer of job.json and progress.md.

Every stage move is checked against evidence files written by the agents in docs/<job>/
(requirements.md, plan.md, design.md, briefing.md, workplan.md, tests.md, build*.md, rounds/N/checks.md,
rounds/N/review.md, rounds/N/package.md, walkthrough.md) and README.md / AGENTS.md / CLAUDE.md in
the workspace root. If the evidence is missing or wrong, the move is refused (exit 3) and the
orchestrator must not work around it.

Usage (run from the workspace root, i.e. the folder Claude Code is open in):
  job.py create <name> [--layout L]    new job at stage "intake"; L = auto|new|existing (auto: an
                                       existing project at the root is worked on in place)
  job.py next <job>                    JSON: what the orchestrator does next
  job.py advance <job> <stage>         move a job, checking evidence
  job.py approve <job>                 approve-plan -> spec (only after the user approved)
  job.py answer <job> --file F         needs-info/approve-plan -> intake, with the user's reply
  job.py followup <job> --file F       change request on a finished job -> intake (new version)
  job.py regate <job>                  after the user's own code edits: gate + review again
  job.py package <job>                 check the containers of a done job (runs by itself when DEPLOY is docker|k8s)
  job.py resume <job> <stage> --file F needs-human -> build|tests|spec with a note
  job.py restore <job>                 put back approved docs that were changed after their lock
  job.py reject <job> --reason TEXT
  job.py status [job]                  table of jobs, or one job's details
  job.py latest                        id of the most recently updated job
  job.py dashboard                     install factory/dashboard.html + .claude/launch.json entry
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402  (scripts folder on sys.path first)
    CHECKS_FILE,
    CONFIG,
    LOCKED_DOCS,
    SCRIPTS,
    changed_docs,
    changed_since,
    code_root,
    docs_dir,
    e2e_files,
    first_line,
    forbidden_hits,
    header_value,
    is_existing,
    kind_cfg,
    lock_docs,
    owner,
    pick_python,
    round_dir,
    services,
    sha256,
    source_sha,
    state_dir,
    svc_dir,
    test_files,
    tests_sha,
    write_baseline,
    write_file_list,
)

WALKTHROUGH = "walkthrough.md"  # not "report.md": Claude Code blocks subagents writing report files

TRANSITIONS: dict[str, set[str]] = {
    "intake": {"approve-plan", "spec", "needs-info", "rejected"},
    "needs-info": {"intake", "rejected"},
    "approve-plan": {"spec", "intake", "rejected"},
    "spec": {"tests"},
    "tests": {"build"},
    "build": {"gate", "tests", "needs-human"},
    "gate": {"review", "build", "needs-human"},
    "review": {"report", "build", "tests", "needs-human"},
    "report": {"done"},
    "done": set(),  # left only by the followup, regate and package commands
    "package": {"done", "build"},  # optional, started on a done job by 'job.py package'
    "needs-human": {"build", "tests", "spec", "rejected"},
    "rejected": set(),
}

AGENT_FOR_STAGE = {
    "intake": ("cf-intake", "intake"),
    "spec": ("cf-spec-writer", "spec"),
    "tests": ("cf-test-writer", "tests"),
    "review": ("cf-reviewer", "review"),
    "report": ("cf-explainer", "report"),
}

LIVE_STAGES = {"intake", "spec", "tests", "build", "gate", "review", "package", "report"}
MAX_DISPUTES = 2
SERVICE_RE = re.compile(r"^([a-z][a-z0-9-]*)\s*:\s*([a-z]+)(?:\s*@\s*(\S+))?$")  # name:type[@path]


class Refused(Exception):
    pass


# ---------------------------------------------------------------- helpers

def now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def root_dir(args: argparse.Namespace) -> Path:
    return Path(args.root).resolve() if getattr(args, "root", None) else Path.cwd().resolve()


def load(root: Path, job_id: str) -> dict[str, Any]:
    p = state_dir(root, job_id) / "job.json"
    if not p.exists():
        raise Refused(f"no such job: {job_id} (looked in {p.parent})")
    data: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
    return data


def save(root: Path, job: dict[str, Any]) -> None:
    job["updated"] = now()
    p = state_dir(root, job["id"]) / "job.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    write_progress(root, job)
    write_file_list(root, job["id"])


def log(job: dict[str, Any], frm: str, to: str, note: str = "") -> None:
    job.setdefault("history", []).append({"at": now(), "from": frm, "to": to, "note": note})


def model_for(job: dict[str, Any], key: str) -> str:
    model = CONFIG["models"][key]
    if isinstance(model, dict):
        return str(model.get(job.get("difficulty") or "medium", "sonnet"))
    return str(model)


def build_files(root: Path, job: dict[str, Any]) -> list[Path]:
    dd = docs_dir(root, job["id"])
    return [dd / f"build-{s['name']}.md" for s in services(job)]


def missing_headings(path: Path, headings: list[str]) -> list[str]:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    return [h for h in headings if h not in text]


def bump_round(root: Path, job: dict[str, Any], frm: str, reason: str, to: str = "build") -> None:
    job["round"] += 1
    if job["round"] - job.get("round_base", 0) > CONFIG["max_rounds"]:  # counted since the last resume
        job["stage"] = "needs-human"
        log(job, frm, "needs-human", f"round limit {CONFIG['max_rounds']} reached: {reason}")
        (docs_dir(root, job["id"]) / "decision.md").write_text(
            f"NEEDS-HUMAN\n\nRound limit ({CONFIG['max_rounds']}) reached. Last reason: {reason}\n",
            encoding="utf-8",
        )
    else:
        job["stage"] = to
        log(job, frm, to, reason)


def too_many_disputes(dd: Path, job: dict[str, Any]) -> bool:
    """Count a dispute of the locked tests; past the limit the user decides."""
    job["disputes"] = job.get("disputes", 0) + 1
    if job["disputes"] <= MAX_DISPUTES:
        return False
    (dd / "decision.md").write_text(
        f"NEEDS-HUMAN\n\nThe acceptance tests were disputed {job['disputes']} times. See the build-*.md "
        "files, the last review.md and tests.md.\n", encoding="utf-8")
    return True


def parse_services(text: str, kind: str, root: Path, existing: bool) -> list[dict[str, str]]:
    """name:type entries; in an existing repo name:type@path, where path is the folder the service
    already lives in, relative to the workspace root ('.' when it is the root itself)."""
    want = CONFIG["kinds"][kind]["service_types"]
    out: list[dict[str, str]] = []
    for part in text.split(","):
        m = SERVICE_RE.match(part.strip())
        if not m or m.group(2) not in want:
            fmt = "name:type@path" if existing else "name:type"
            raise Refused(f"bad SERVICES entry '{part.strip()}' for KIND {kind}; use {fmt} with type in {want}")
        svc = {"name": m.group(1), "type": m.group(2)}
        path = m.group(3)
        if existing:
            if not path:
                raise Refused(f"SERVICES entry '{part.strip()}': this job works in an existing repo, so give "
                              "the folder the service already lives in, e.g. api:python@. or web:react@frontend")
            target = (root / path).resolve()
            if target != root and root not in target.parents:
                raise Refused(f"SERVICES path '{path}' is outside the workspace root")
            if not target.is_dir():
                raise Refused(f"SERVICES path '{path}' is not an existing folder; an existing repo keeps its layout")
            svc["path"] = Path(path).as_posix().strip("/") or "."
        elif path:
            raise Refused(f"SERVICES entry '{part.strip()}': @path is only for existing repos; a new project "
                          "puts a single service at the repo root and several in one folder each")
        elif svc["name"] in CONFIG["reserved_folders"]:
            raise Refused(f"service name '{svc['name']}' is a reserved folder name; pick another, e.g. 'backend'")
        out.append(svc)
    missing = [t for t in want if not any(s["type"] == t for s in out)]
    if missing:
        raise Refused(f"KIND {kind} needs at least one service of each type {want}; missing {missing}")
    if not existing:  # the repo is the project: one service is the root, several get a folder each
        for s in out:
            s["path"] = "." if len(out) == 1 else s["name"]
    return out


def check_storage(req: Path) -> str:
    """STORAGE header. A JSON file is allowed only if the user said yes to it in Clarifications."""
    storage = (header_value(req, "STORAGE") or CONFIG["storage"]["default"]).lower()
    if "json" in storage:
        rows = [ln for ln in req.read_text(encoding="utf-8").splitlines()
                if ln.lstrip().startswith("|") and "json" in ln.lower()]
        sources = [ln.strip().strip("|").split("|")[-1].strip().lower() for ln in rows]
        if not any(src in ("user", "default (user accepted)") for src in sources):
            raise Refused("STORAGE is json, but no Clarifications row about JSON storage has Source 'user'; "
                          "ask the user for permission first (NEEDS-INFO)")
    return storage


def run_quiet(cmd: list[str], cwd: Path) -> tuple[int, str]:
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return res.returncode, (res.stdout + res.stderr)


# ---------------------------------------------------------------- tests lock

def check_tests_and_lock(root: Path, job: dict[str, Any]) -> None:
    dd, sd = docs_dir(root, job["id"]), code_root(root, job)
    if not first_line(dd / "tests.md").startswith("STATUS: READY"):
        raise Refused("tests.md must start with 'STATUS: READY'")
    all_files = [p for p in test_files(root, job) if p.exists()]
    svcs = services(job)
    existing = is_existing(job)
    # An existing repo already has tests that pass and may not follow the factory's naming or lint
    # rules: the checks below look only at the tests this job added or changed.
    files = changed_since(root, job, all_files, "baseline") if existing else all_files
    py_tests = [p for p in files if p.suffix == ".py"]
    if not py_tests:
        raise Refused("no new or changed Python acceptance tests found" if existing else
                      "no Python acceptance tests found (expected tests/test_*.py in each Python service folder)")
    names: list[str] = []
    for p in py_tests:
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except SyntaxError as e:
            raise Refused(f"{p.name} does not parse: {e}") from e
        names += [n.name for n in ast.walk(tree)
                  if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test_")]
    missing = [pre for pre in kind_cfg(job)["test_prefixes"] if not any(n.startswith(pre) for n in names)]
    if missing:
        raise Refused(f"no tests named {missing}* (found {len(names)} Python tests)")
    for s in svcs:
        if s["type"] == "react" and not any(p.suffix in (".ts", ".tsx") and owner(root, job, p) == s["name"]
                                            for p in files):
            raise Refused(f"service '{s['name']}' has no {'new or changed ' if existing else ''}*.test.ts(x) files")
    e2e = e2e_files(root, job)
    if not existing and job.get("kind") == "fullstack" and not any(
            "def test_e2e_" in p.read_text(encoding="utf-8") for p in e2e):
        raise Refused("a fullstack job needs a browser test of the running app: "
                      "e2e/test_*.py with at least one test_e2e_* function")
    hits = [h for h in forbidden_hits(root, job) if any(h.startswith(p.resolve().relative_to(root).as_posix())
                                                         for p in files)]
    if hits:
        raise Refused(f"tests contain forbidden patterns: {hits}")

    py = pick_python(root)
    code, out = run_quiet([py, "-m", "ruff", "check", "--no-cache", "--select", CONFIG["ruff_select"],
                           "--line-length", str(CONFIG["ruff_line_length"]), *[str(p) for p in py_tests]], sd)
    if code != 0:
        raise Refused(f"tests fail ruff; fix them before locking:\n{out[-1500:]}")

    # ATDD red phase: with no implementation yet, the Python tests must fail.
    if existing:
        red_phase_existing(root, job)
    elif any((svc_dir(root, job, s) / "app").exists() for s in svcs if s["type"] == "python"):
        job["red_phase"] = "skipped: implementation already exists (re-lock after a dispute or change request)"
    else:
        # Not the browser tests: they fail without a browser plugin anyway, which would prove nothing.
        unit = [str(p) for p in py_tests if p not in e2e]
        code, out = run_quiet([py, "-B", "-m", "pytest", *unit, "-q", "-p", "no:cacheprovider"], sd)
        if code == 0:
            raise Refused("red phase failed: tests PASS without any implementation")
        job["red_phase"] = f"confirmed for Python tests (pytest exit {code}) at {now()}" + (
            "; UI and browser tests run from the first gate (the builders install the dependencies)"
            if any(s["type"] == "react" for s in svcs) else "")
    job["tests_sha"] = tests_sha(root, job)
    job["tests_files"] = [p.resolve().relative_to(root).as_posix() for p in all_files]
    job["test_count"] = len(names)
    job["tests_locked_at"] = now()


def red_phase_existing(root: Path, job: dict[str, Any]) -> None:
    """Existing repo: this version's new or changed Python tests must fail before the build,
    run with the repo's own environment (uv when the service has a pyproject.toml)."""
    if job.get("tests_sha"):
        job["red_phase"] = "skipped: re-lock after a dispute (the build already started)"
        return
    failed: list[str] = []
    for s in services(job):
        if s["type"] != "python":
            continue
        d = svc_dir(root, job, s)
        mine = [p for p in test_files(root, job) if p.suffix == ".py" and owner(root, job, p) == s["name"]]
        new = changed_since(root, job, mine, "version")
        if not new:
            continue
        runner = ["uv", "run", "--quiet"] if (d / "pyproject.toml").exists() else [pick_python(root), "-B", "-m"]
        code, out = run_quiet([shutil.which(runner[0]) or runner[0], *runner[1:], "pytest",
                               *[str(p) for p in new], "-q", "-p", "no:cacheprovider"], d)
        if code == 0:
            raise Refused(f"red phase failed: this version's new or changed tests in '{s['name']}' PASS before "
                          f"any implementation change:\n{out[-1500:]}")
        failed.append(f"{s['name']} (pytest exit {code}, {len(new)} files)")
    if not failed:
        ui = [p for p in test_files(root, job) if p.suffix in (".ts", ".tsx")]
        if not changed_since(root, job, ui, "version"):
            raise Refused("red phase: this version has no new or changed tests")
        job["red_phase"] = "n/a: this version changed only UI tests; they run from the first gate"
        return
    job["red_phase"] = f"confirmed for this version's new or changed Python tests: {', '.join(failed)} at {now()}"


# ---------------------------------------------------------------- evidence

def check_and_move(root: Path, job: dict[str, Any], to: str) -> None:
    frm = job["stage"]
    if to not in TRANSITIONS.get(frm, set()):
        raise Refused(f"illegal transition {frm} -> {to}; allowed: {sorted(TRANSITIONS.get(frm, set()))}")
    dd = docs_dir(root, job["id"])
    if frm not in ("intake", "needs-info", "approve-plan"):
        changed = changed_docs(root, job)
        if changed:
            raise Refused(f"approved docs changed after they were locked: {changed}. Put them back with "
                          "'job.py restore <job>'; a real change needs a change request (followup)")

    if frm == "intake":
        req = dd / "requirements.md"
        decision = header_value(req, "DECISION")
        want = {"spec": "ACCEPT", "approve-plan": "ACCEPT", "needs-info": "NEEDS-INFO", "rejected": "REJECT"}[to]
        if decision != want:
            raise Refused(f"requirements.md DECISION is '{decision or 'missing'}', need '{want}' to move to {to}")
        if to == "needs-info" and "## Questions" not in req.read_text(encoding="utf-8"):
            raise Refused("NEEDS-INFO needs a '## Questions' section in requirements.md")
        if want == "ACCEPT":
            if CONFIG.get("plan_approval", True) and to == "spec":
                raise Refused("plan approval is on: move intake -> approve-plan and let the user approve")
            confidence = header_value(req, "CONFIDENCE").lower()
            if confidence != "high":
                raise Refused(f"ACCEPT needs 'CONFIDENCE: high' (got '{confidence or 'missing'}'); "
                              "ask the user instead (NEEDS-INFO)")
            kind = header_value(req, "KIND").lower()
            if kind not in CONFIG["kinds"]:
                raise Refused(f"requirements.md needs 'KIND: {'|'.join(CONFIG['kinds'])}'")
            diff = header_value(req, "DIFFICULTY").lower()
            if diff not in ("easy", "medium", "hard"):
                raise Refused("requirements.md needs 'DIFFICULTY: easy|medium|hard'")
            if not (dd / "plan.md").exists():
                raise Refused("plan.md is missing; intake writes the plan the user approves")
            job["kind"] = kind
            job["difficulty"] = diff
            job["title"] = header_value(req, "TITLE") or job.get("title", job["id"])
            job["deploy"] = (header_value(req, "DEPLOY") or "local").lower()
            if job["deploy"] in ("docker", "k8s"):  # containers were asked for: done hands over to the package check
                job["repackage"] = True
            job["stack"] = header_value(req, "STACK")
            job["services"] = parse_services(header_value(req, "SERVICES"), kind, root.resolve(), is_existing(job))
            job["storage"] = check_storage(req)

    elif frm == "approve-plan":
        if to == "spec" and not job.pop("_approved", False):
            raise Refused("use 'job.py approve <job>' after the user approves the plan")

    elif frm == "spec":
        design = dd / "design.md"
        if not first_line(design).startswith("SPEC:"):
            raise Refused("design.md must start with 'SPEC: <title>'")
        miss = missing_headings(design, kind_cfg(job)["spec_headings"])
        if miss:
            raise Refused(f"design.md is missing sections: {miss}")
        if not (dd / "briefing.md").exists():
            raise Refused("briefing.md is missing")
        check_workplan(dd / "workplan.md", job)
        if is_existing(job):
            check_checks_json(dd / CHECKS_FILE, job)
        check_agent_docs(root, job)

    elif frm == "tests":
        check_tests_and_lock(root, job)

    elif frm == "build":
        texts = {p: p.read_text(encoding="utf-8") if p.exists() else "" for p in build_files(root, job)}
        if to == "gate":
            not_ready = [p.name for p, t in texts.items() if not t.lstrip().startswith("STATUS: READY")]
            if not_ready:
                raise Refused(f"not READY yet: {not_ready}")
            if tests_sha(root, job) != job.get("tests_sha"):
                raise Refused("acceptance tests changed after they were locked; builders may not edit tests")
            if f"{source_sha(root, job)}:{job.get('tests_sha')}" == job.get("failed_gate"):
                raise Refused("the code and tests are exactly what failed the last gate: change the code, or "
                              "raise a DISPUTE (STATUS: BLOCKED) when a test is wrong or flaky")
        elif to == "tests":
            if not any(t.lstrip().startswith("STATUS: BLOCKED") and "DISPUTE:" in t for t in texts.values()):
                raise Refused("moving back to tests needs a build file with 'STATUS: BLOCKED' and a 'DISPUTE:' line")
            if too_many_disputes(dd, job):
                to = "needs-human"
        elif to == "needs-human" and not any(t.lstrip().startswith("STATUS: BLOCKED") for t in texts.values()):
            raise Refused("needs-human from build requires a build file with 'STATUS: BLOCKED'")

    elif frm == "gate":
        checks = round_dir(root, job) / "checks.md"
        gate = first_line(checks)
        if to == "review":
            if gate != "GATE: PASS":
                raise Refused(f"{checks.name} says '{gate or 'missing'}'; run the gate first")
            if header_value(checks, "SOURCE_SHA") != source_sha(root, job):
                raise Refused("the code changed after the gate ran; re-run the gate")
            job["gate_source_sha"] = source_sha(root, job)
        elif to == "build":
            if gate != "GATE: FAIL":
                raise Refused("gate -> build needs a 'GATE: FAIL' checks.md for this round")
            job["failed_gate"] = f"{header_value(checks, 'SOURCE_SHA')}:{header_value(checks, 'TESTS_SHA')}"
            bump_round(root, job, frm, f"gate failed in round {job['round']}")
            return

    elif frm == "review":
        review = round_dir(root, job) / "review.md"
        verdict = first_line(review)
        if to == "report":
            if verdict != "VERDICT: PASS":
                raise Refused(f"review.md says '{verdict or 'missing'}'")
            miss = missing_headings(review, CONFIG["review_headings"])
            if miss:
                raise Refused(f"review.md is missing sections: {miss}")
            unchanged_since_gate(root, job)
        elif to == "build":
            if verdict != "VERDICT: CHANGES":
                raise Refused("review -> build needs 'VERDICT: CHANGES'")
            bump_round(root, job, frm, f"review requested changes in round {job['round']}")
            return
        elif to == "tests":  # a locked test that can't fail, or that forces test-only code
            text = review.read_text(encoding="utf-8") if review.exists() else ""
            if verdict != "VERDICT: CHANGES" or not re.search(r"^DISPUTE: ", text, re.MULTILINE):
                raise Refused("review -> tests needs 'VERDICT: CHANGES' and a 'DISPUTE: <test> - <why>' line")
            if too_many_disputes(dd, job):
                job["stage"] = "needs-human"
                log(job, frm, "needs-human", "test dispute limit reached")
                return
            bump_round(root, job, frm, f"review disputes a locked test in round {job['round']}", to="tests")
            return
        elif to == "needs-human":  # builders can't fix a misread requirement; the user decides
            if verdict != "VERDICT: MISREAD":
                raise Refused("review -> needs-human needs 'VERDICT: MISREAD'")
            (dd / "decision.md").write_text(
                f"NEEDS-HUMAN\n\nThe reviewer found that the requirements misread the brief. See "
                f"rounds/{job['round']}/review.md, '## Independent check'.\n", encoding="utf-8")

    elif frm == "package":
        pkg = round_dir(root, job) / "package.md"
        result = first_line(pkg)
        if to == "done":
            if result not in ("PACKAGE: PASS", "PACKAGE: BLOCKED"):
                raise Refused(f"package.md says '{result or 'missing'}'; run the package check "
                              "(FAIL goes to build)")
            unchanged_since_gate(root, job)
            job["package"] = f"{result.split(': ')[1]} in round {job['round']}"
            job.pop("repackage", None)
            log(job, frm, to, f"package check {job['package']}")
            job["stage"] = to
            return
        elif to == "build":
            if result != "PACKAGE: FAIL":
                raise Refused("package -> build needs 'PACKAGE: FAIL'")
            job["repackage"] = True  # once the fixed code reaches done again, re-run the package check
            bump_round(root, job, frm, f"package check failed in round {job['round']}")
            return

    elif frm == "report":
        walk = dd / WALKTHROUGH
        if not walk.exists():
            raise Refused(f"{WALKTHROUGH} is missing")
        miss = missing_headings(walk, kind_cfg(job)["walkthrough_headings"])
        if miss:
            raise Refused(f"{WALKTHROUGH} is missing sections: {miss}")
        ref = f"{CONFIG['docs_dir']}/{job['id']}"
        readme = root / "README.md"
        if not readme.exists() or ref not in readme.read_text(encoding="utf-8").replace("\\", "/"):
            raise Refused(f"README.md is missing or does not mention {ref}")
        check_agent_docs(root, job, ref)
        docs = [walk, readme, root / "CLAUDE.md", *[p for p in [root / "AGENTS.md"] if p.exists()]]
        stale = [p.name for p in docs if p.stat().st_mtime < job.get("report_started", 0)]
        if stale:  # each cycle (first build, followup, regate) must leave the docs current
            raise Refused(f"not updated in this report stage: {stale}; the explainer rewrites them every cycle")
        unchanged_since_gate(root, job)

    if to == "spec" and frm in ("intake", "approve-plan"):
        job["docs_lock"] = {}  # a newly approved plan starts a new set of locked docs
        lock_docs(root, job, "approve-plan")
    elif frm in LOCKED_DOCS and to != "rejected" and frm != "approve-plan":
        lock_docs(root, job, frm)
    if to == "report":
        job["report_started"] = dt.datetime.now().timestamp() - 1  # 1 s slack for coarse file times
    log(job, frm, to)
    job["stage"] = to


def check_workplan(path: Path, job: dict[str, Any]) -> None:
    """workplan.md: who builds what, in which files, in which order, and how each task is checked."""
    if not first_line(path).startswith("WORKPLAN:"):
        raise Refused("workplan.md must exist and start with 'WORKPLAN: <title>'")
    miss = missing_headings(path, CONFIG["workplan_headings"])
    if miss:
        raise Refused(f"workplan.md is missing sections: {miss}")
    text = path.read_text(encoding="utf-8")
    tasks = [f"### Task: {s['name']}" for s in services(job)] + ["### Task: tests"]
    missing = [t for t in tasks if t not in text]
    if missing:
        raise Refused(f"workplan.md needs one task per service plus the tests: missing {missing}")


def check_checks_json(path: Path, job: dict[str, Any]) -> None:
    """Existing repo: the spec writer declares the repo's own gate commands per service.

    {"services": {"<name>": {"steps": [{"name": str, "cmd": [str, ...], "timeout"?: int, "env"?: {str: str}}],
                             "smoke"?: {"cmd": [..., "{port}", ...], "path": "/health", "env"?: {...}}}}}
    Commands run from the service folder. Each service must run its tests (pytest for python;
    npm test or vitest for react).
    """
    if not path.exists():
        raise Refused(f"{CHECKS_FILE} is missing: an existing-repo job declares the repo's own gate commands there")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise Refused(f"{CHECKS_FILE} is not valid JSON: {e}") from e

    def is_cmd(v: Any) -> bool:
        return isinstance(v, list) and bool(v) and all(isinstance(a, str) and a for a in v)

    def is_env(v: Any) -> bool:
        return v is None or (isinstance(v, dict) and all(isinstance(k, str) and isinstance(x, str)
                                                         for k, x in v.items()))

    declared = data.get("services") if isinstance(data, dict) else None
    if not isinstance(declared, dict):
        raise Refused(f"{CHECKS_FILE} needs a 'services' object")
    for s in services(job):
        cfg = declared.get(s["name"])
        steps = cfg.get("steps") if isinstance(cfg, dict) else None
        if not isinstance(steps, list) or not steps:
            raise Refused(f"{CHECKS_FILE}: service '{s['name']}' needs a non-empty 'steps' list")
        for st in steps:
            if not (isinstance(st, dict) and isinstance(st.get("name"), str) and is_cmd(st.get("cmd"))
                    and isinstance(st.get("timeout", 1), int) and is_env(st.get("env"))):
                raise Refused(f"{CHECKS_FILE}: bad step in '{s['name']}': {st!r} (need name, cmd list, "
                              "optional int timeout and string env)")
        words = [a.lower() for st in steps for a in st["cmd"]]
        runs_tests = any("pytest" in a for a in words) if s["type"] == "python" else \
            any(a in ("test", "vitest") or "vitest" in a for a in words)
        if not runs_tests:
            raise Refused(f"{CHECKS_FILE}: service '{s['name']}' has no step that runs its tests "
                          f"({'pytest' if s['type'] == 'python' else 'npm test / vitest'})")
        smoke = cfg.get("smoke") if isinstance(cfg, dict) else None
        if smoke is not None and not (isinstance(smoke, dict) and is_cmd(smoke.get("cmd"))
                                      and "{port}" in " ".join(smoke["cmd"])
                                      and str(smoke.get("path", "")).startswith("/") and is_env(smoke.get("env"))):
            raise Refused(f"{CHECKS_FILE}: smoke for '{s['name']}' needs a cmd containing '{{port}}', a path "
                          "starting with '/', and an optional string env")


def check_agent_docs(root: Path, job: dict[str, Any], must_mention: str = "") -> None:
    claude_md = root / "CLAUDE.md"
    if is_existing(job):
        # Keep the repo's own agent docs as they are: CLAUDE.md must exist (and point to this job's
        # docs once the job is finished); AGENTS.md is optional and its structure is left alone.
        if not claude_md.exists():
            raise Refused("CLAUDE.md is missing in the workspace root")
        if must_mention and must_mention not in claude_md.read_text(encoding="utf-8").replace("\\", "/"):
            raise Refused(f"CLAUDE.md does not mention {must_mention}")
        return
    agents = root / "AGENTS.md"
    if not agents.exists():
        raise Refused("AGENTS.md is missing in the workspace root")
    if must_mention and must_mention not in agents.read_text(encoding="utf-8").replace("\\", "/"):
        raise Refused(f"AGENTS.md does not mention {must_mention}")
    if not claude_md.exists() or "@AGENTS.md" not in claude_md.read_text(encoding="utf-8"):
        raise Refused("CLAUDE.md must exist and import '@AGENTS.md'")


def unchanged_since_gate(root: Path, job: dict[str, Any]) -> None:
    if source_sha(root, job) != job.get("gate_source_sha") or tests_sha(root, job) != job.get("tests_sha"):
        raise Refused("files changed after the gate passed; use 'job.py regate <job>' to re-verify them")


# ---------------------------------------------------------------- progress.md

def write_progress(root: Path, job: dict[str, Any]) -> None:
    dd = docs_dir(root, job["id"])
    if not dd.exists():
        return
    lines = [f"# Progress: {job.get('title') or job['id']}", "",
             f"- **Stage:** {job['stage']}  ·  **Round:** {job['round']}  ·  **Version:** {job['version']}",
             f"- **Kind:** {job.get('kind') or '-'}  ·  **Difficulty:** {job.get('difficulty') or '-'}"
             f"  ·  **Deploy:** {job.get('deploy') or '-'}  ·  **Storage:** {job.get('storage') or '-'}"
             f"  ·  **Package:** {job.get('package') or 'not run'}  ·  **Layout:** {job.get('layout') or 'new'}"]
    if job.get("services"):
        lines.append("- **Services:** " + ", ".join(f"{s['name']} ({s['type']})" for s in job["services"]))
    if job.get("test_count"):
        lines.append(f"- **Acceptance tests:** {job['test_count']} Python tests locked at "
                     f"{job.get('tests_locked_at', '-')}; red phase: {job.get('red_phase', '-')}")
    waiting = {"needs-info": "your answers to the questions in requirements.md",
               "approve-plan": "your approval of plan.md (or changes)",
               "needs-human": "your decision (see decision.md)"}.get(job["stage"])
    if waiting:
        lines.append(f"- **Waiting on you:** {waiting}")
    lines += ["", "## Timeline", "", "| Stage | Started | Duration | Why it ended |", "|---|---|---|---|"]
    prev, stage = dt.datetime.fromisoformat(job["created"]), "intake"
    for e in job.get("history", []):
        at = dt.datetime.fromisoformat(e["at"])
        lines.append(f"| {stage} | {prev:%H:%M:%S} | {fmt_secs((at - prev).total_seconds())} | "
                     f"{str(e.get('note', '')).replace('|', '/')} |")
        prev, stage = at, e["to"]
    running = job["stage"] in LIVE_STAGES
    lines.append(f"| **{job['stage']}** | {prev:%H:%M:%S} | {'running' if running else '-'} | |")
    lines += ["", "## Rounds", "", "| Round | Gate | Review | Package |", "|---|---|---|---|"]
    rounds_root = dd / "rounds"
    nums = sorted(int(p.name) for p in rounds_root.iterdir() if p.name.isdigit()) if rounds_root.exists() else []
    for n in nums:
        rd = rounds_root / str(n)
        lines.append(f"| {n} | {first_line(rd / 'checks.md') or '-'} | {first_line(rd / 'review.md') or '-'} | "
                     f"{first_line(rd / 'package.md') or '-'} |")
    if not nums:
        lines.append("| - | - | - | - |")
    (dd / "progress.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def fmt_secs(s: float) -> str:
    s = int(max(0, s))
    return f"{s}s" if s < 60 else f"{s // 60}m{s % 60:02d}s" if s < 3600 else f"{s // 3600}h{(s % 3600) // 60:02d}m"


# ---------------------------------------------------------------- commands

def cmd_create(args: argparse.Namespace) -> None:
    root = root_dir(args)
    base = re.sub(r"[^a-z0-9]+", "-", args.name.lower()).strip("-")[:40] or "problem"
    job_id, n = base, 2
    while state_dir(root, job_id).exists() or docs_dir(root, job_id).exists():
        job_id, n = f"{base}-{n}", n + 1
    layout = args.layout if args.layout != "auto" else detect_layout(root)
    state_dir(root, job_id).mkdir(parents=True)
    docs_dir(root, job_id).mkdir(parents=True)
    job = {
        "id": job_id, "title": args.name, "stage": "intake", "round": 1, "version": 1,
        "kind": None, "difficulty": None, "layout": layout, "created": now(), "history": [],
    }
    if layout == "existing":
        write_baseline(root, job, first=True)  # what was already there before the job
    save(root, job)
    install_dashboard(root)
    print(json.dumps(paths(root, job), indent=2))


def detect_layout(root: Path) -> str:
    """'existing' when the workspace root already holds a project (its code stays where it is)."""
    return "existing" if any((root / m).exists() for m in CONFIG["existing_markers"]) else "new"


DASHBOARD_PORT = 8765


def install_dashboard(root: Path) -> Path:
    """Copy the dashboard page into <root>/factory/ (refreshes it if the template changed)."""
    src = SCRIPTS.parent / "dashboard.html"
    dst = root / "factory" / "dashboard.html"
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.exists() and sha256(src) != sha256(dst):
        dst.write_bytes(src.read_bytes())
    return dst


def cmd_dashboard(args: argparse.Namespace) -> None:
    """Install the dashboard and a .claude/launch.json entry for the app's browser pane."""
    root = root_dir(args)
    install_dashboard(root)
    launch = root / ".claude" / "launch.json"
    entry = {
        "name": "code-factory-dashboard",
        "runtimeExecutable": "python",
        "runtimeArgs": ["-m", "http.server", str(DASHBOARD_PORT), "--bind", "127.0.0.1"],
        "port": DASHBOARD_PORT,
    }
    data: dict[str, Any] = {"version": "0.0.1", "configurations": []}
    if launch.exists():
        data = json.loads(launch.read_text(encoding="utf-8"))
    configs = data.setdefault("configurations", [])
    if not any(c.get("name") == entry["name"] for c in configs):
        configs.append(entry)
        launch.parent.mkdir(parents=True, exist_ok=True)
        launch.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "launch_config": entry["name"],
        "serve": f"python -m http.server {DASHBOARD_PORT} --bind 127.0.0.1   (from {root})",
        "url": f"http://127.0.0.1:{DASHBOARD_PORT}/factory/dashboard.html",
    }, indent=2))


def paths(root: Path, job: dict[str, Any]) -> dict[str, Any]:
    sd, dd = code_root(root, job), docs_dir(root, job["id"])
    out: dict[str, Any] = {
        "job": job["id"],
        "layout": job.get("layout") or "new",
        "job_folder": str(dd),
        "state_folder": str(state_dir(root, job["id"])),
        "solution_folder": str(sd),
        "brief_file": str(dd / "brief.md"),
    }
    if services(job):
        out["services"] = {s["name"]: str(svc_dir(root, job, s)) for s in services(job)}
    return out


def cmd_next(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    stage = job["stage"]
    p = paths(root, job)
    dd = docs_dir(root, job["id"])
    out: dict[str, Any] = {"job": job["id"], "stage": stage, "round": job["round"]}
    header = (f"Job: {job['id']}. Job folder: {p['job_folder']}. Solution folder: {p['solution_folder']}. "
              f"Workspace root: {root}. Kind: {job.get('kind') or 'unknown'}. "
              f"Storage: {job.get('storage') or 'not decided'}. Deploy: {job.get('deploy') or 'not decided'}. "
              f"Round: {job['round']}. Version: {job['version']}. Layout: {p['layout']}."
              + (" Service folders: " + ", ".join(f"{s['name']} ({s['type']}) at {svc_dir(root, job, s)}"
                                                  for s in services(job)) + "." if services(job) else ""))
    ctx: list[str] = []
    if is_existing(job):
        ctx.append("EXISTING REPO: the solution folder is the workspace root, which already holds a project. "
                   "Preserve its structure: keep each service in the folder it already has, follow the repo's "
                   "own conventions, tooling, test layout and docs (read its CLAUDE.md / AGENTS.md / README.md "
                   "first), change only what this job needs, and never move, rename or reformat existing "
                   f"files. The gate runs the repo's own commands from {dd / CHECKS_FILE}.")
    if stage == "intake":
        ctx.append(f"Default stack: {CONFIG['default_stack']}.")
        notes = sorted(dd.glob("answers-*.md"), key=lambda q: int(q.stem.split("-")[1]))
        if notes:
            ctx.append(f"The user's latest reply to your questions or plan: {notes[-1]}")
    if job.get("change_request") and stage in ("intake", "spec", "tests", "build", "review", "report"):
        ctx.append(f"This version implements the change request in {job['change_request']}.")
    if stage == "build" and job["round"] > 1:
        prev = round_dir(root, job, job["round"] - 1)
        for f in ("checks.md", "review.md", "package.md"):
            if (prev / f).exists():
                ctx.append(f"Fix what {prev / f} reports.")
    if stage == "tests" and job.get("disputes"):
        prev = round_dir(root, job, job["round"] - 1) / "review.md"
        by_review = prev.exists() and re.search(r"^DISPUTE: ", prev.read_text(encoding="utf-8"), re.MULTILINE)
        ctx.append(f"The reviewer disputes a test: read the DISPUTE lines in {prev} and decide." if by_review
                   else "A builder disputes a test: read the build file(s) in the job folder and decide.")
    prompt = header + (" " + " ".join(ctx) if ctx else "")

    if stage == "build":
        spawns = []
        for s in services(job):
            st = CONFIG["service_types"][s["type"]]
            spawns.append({"subagent_type": st["agent"], "model": model_for(job, st["model_key"]),
                           "prompt": f"{prompt} Service: {s['name']} ({s['type']}). "
                                     f"Service folder: {svc_dir(root, job, s)}."})
        out.update({"action": "spawn-parallel", "agents": spawns})
    elif stage in AGENT_FOR_STAGE:
        agent, key = AGENT_FOR_STAGE[stage]
        out.update({"action": "spawn", "subagent_type": agent, "model": model_for(job, key), "prompt": prompt})
    elif stage == "gate":
        out.update({"action": "gate", "command": f'python "{SCRIPTS / "checks.py"}" {job["id"]}'})
    elif stage == "package":
        out.update({"action": "package", "command": f'python "{SCRIPTS / "checks.py"}" --package {job["id"]}'})
    elif stage == "needs-info":
        out.update({"action": "ask-user", "show": "## Questions", "file": str(dd / "requirements.md")})
    elif stage == "approve-plan":
        out.update({"action": "ask-user", "show": "plan.md, plus the assumptions in requirements.md",
                    "file": str(dd / "plan.md")})
    elif stage == "needs-human":
        out.update({"action": "ask-user", "file": str(dd / "decision.md")})
    elif stage == "done" and job.get("repackage"):
        out.update({"action": "start-package", "command": f'python "{SCRIPTS / "job.py"}" package {job["id"]}'})
    else:
        out.update({"action": "stop", "walkthrough": str(dd / WALKTHROUGH), "readme": str(root / "README.md")})
    print(json.dumps(out, indent=2))


def cmd_advance(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    check_and_move(root, job, args.stage)
    save(root, job)
    print(f"{job['id']}: now at stage '{job['stage']}' (round {job['round']})")


def copy_note(root: Path, job: dict[str, Any], prefix: str, src: str) -> Path:
    dd = docs_dir(root, job["id"])
    k = len(list(dd.glob(f"{prefix}-*.md"))) + 1
    dst = dd / f"{prefix}-{k}.md"
    dst.write_text(Path(src).read_text(encoding="utf-8"), encoding="utf-8")
    return dst


def cmd_answer(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] not in ("needs-info", "approve-plan"):
        raise Refused(f"job is at '{job['stage']}', not needs-info or approve-plan")
    dst = copy_note(root, job, "answers", args.file)
    log(job, job["stage"], "intake", f"user reply in {dst.name}")
    job["stage"] = "intake"
    save(root, job)
    print(f"{job['id']}: reply saved to {dst}; back to intake")


def cmd_approve(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] != "approve-plan":
        raise Refused(f"job is at '{job['stage']}', not approve-plan")
    job["_approved"] = True
    check_and_move(root, job, "spec")
    job["history"][-1]["note"] = "plan approved by user"
    save(root, job)
    print(f"{job['id']}: plan approved; now at stage 'spec'")


def cmd_followup(args: argparse.Namespace) -> None:
    """A change request: archive this version's docs and restart at intake."""
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] not in ("done", "needs-human"):
        raise Refused(f"change requests need a finished job; this one is at '{job['stage']}'")
    dst = copy_note(root, job, "feedback", args.file)
    dd = docs_dir(root, job["id"])
    archive = dd / "history" / f"v{job['version']}"
    archive.mkdir(parents=True, exist_ok=True)
    if is_existing(job):  # the red phase of the next version looks at tests changed from here on
        write_baseline(root, job, first=False)
        job.pop("tests_sha", None)
    for name in ("requirements.md", "plan.md"):  # kept in place: intake updates them
        if (dd / name).exists():
            shutil.copy2(dd / name, archive / name)
    for name in ("design.md", "briefing.md", "workplan.md", "tests.md", WALKTHROUGH, "decision.md", "rounds",
                 *[p.name for p in dd.glob("build*.md")], *[p.name for p in dd.glob("answers-*.md")]):
        if (dd / name).exists():
            os.replace(dd / name, archive / name)
    frm = job["stage"]
    job.update({"version": job["version"] + 1, "round": 1, "disputes": 0,
                "change_request": str(dst), "stage": "intake"})
    log(job, frm, "intake", f"change request {dst.name}")
    save(root, job)
    print(f"{job['id']}: change request saved to {dst}; version {job['version']} starts at intake "
          f"(previous docs in {archive})")


def cmd_regate(args: argparse.Namespace) -> None:
    """The user edited code by hand (no requirement change): run the gate and review again."""
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] not in ("review", "report", "done"):
        raise Refused(f"regate works after the gate has passed; this job is at '{job['stage']}'")
    if tests_sha(root, job) != job.get("tests_sha"):
        raise Refused("acceptance tests changed; test changes need a change request (followup)")
    frm = job["stage"]
    job["round"] += 1
    job["stage"] = "gate"
    log(job, frm, "gate", "regate after the user's own code edits")
    save(root, job)
    print(f"{job['id']}: round {job['round']} at stage 'gate'")


def cmd_package(args: argparse.Namespace) -> None:
    """Optional container check on a finished job (not part of the default loop)."""
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] != "done":
        raise Refused(f"the package check runs on a done job; this one is at '{job['stage']}'")
    unchanged_since_gate(root, job)
    log(job, "done", "package", "user asked for the container check")
    job["stage"] = "package"
    save(root, job)
    print(f"{job['id']}: at stage 'package' (round {job['round']})")


def cmd_resume(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    if job["stage"] != "needs-human":
        raise Refused(f"job is at '{job['stage']}', not needs-human")
    if args.stage not in TRANSITIONS["needs-human"] - {"rejected"}:
        raise Refused("resume to build, tests or spec")
    dst = copy_note(root, job, "feedback", args.file)
    job["round"] += 1  # keep counting so earlier rounds' reports stay; the round limit restarts here
    job["round_base"] = job["round"] - 1
    job.pop("failed_gate", None)  # the user decided what happens next
    job["disputes"] = 0
    log(job, "needs-human", args.stage, f"human note {dst.name}")
    job["stage"] = args.stage
    save(root, job)
    print(f"{job['id']}: resumed at {args.stage}; note in {dst}")


def cmd_restore(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    changed = changed_docs(root, job)
    for name in changed:
        bad = docs_dir(root, job["id"]) / name
        if bad.exists():  # keep what was written, for the user to look at
            shutil.copy2(bad, state_dir(root, job["id"]) / f"rejected-{name}")
        shutil.copy2(state_dir(root, job["id"]) / "locked" / name, bad)
    print(f"{job['id']}: restored {changed or 'nothing'}")


def cmd_reject(args: argparse.Namespace) -> None:
    root = root_dir(args)
    job = load(root, args.job)
    log(job, job["stage"], "rejected", args.reason)
    job["stage"] = "rejected"
    save(root, job)
    print(f"{job['id']}: rejected")


def all_jobs(root: Path) -> list[dict[str, Any]]:
    jobs = [json.loads(p.read_text(encoding="utf-8"))
            for p in (root / str(CONFIG["state_dir"])).glob("*/job.json")]
    return sorted(jobs, key=lambda j: j.get("updated", ""), reverse=True)


def cmd_status(args: argparse.Namespace) -> None:
    root = root_dir(args)
    if args.job:
        job = load(root, args.job)
        print(json.dumps({**job, "paths": paths(root, job)}, indent=2))
        return
    jobs = all_jobs(root)
    if not jobs:
        print(f"no jobs under {root / str(CONFIG['state_dir'])}")
        return
    print(f"{'JOB':<32} {'STAGE':<13} {'KIND':<10} {'DIFF':<7} {'ROUND':<6} {'VER':<4} UPDATED")
    for j in jobs:
        print(f"{j['id']:<32} {j['stage']:<13} {str(j.get('kind') or '-'):<10} "
              f"{str(j.get('difficulty') or '-'):<7} {j['round']:<6} {j['version']:<4} {j.get('updated', '')}")


def cmd_latest(args: argparse.Namespace) -> None:
    jobs = all_jobs(root_dir(args))
    if not jobs:
        raise Refused("no jobs yet")
    print(jobs[0]["id"])


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # refusal texts can contain non-ASCII tool output
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", help="workspace root (default: current directory)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name: str, fn: Any, *positional: str, **options: dict[str, Any]) -> None:
        s = sub.add_parser(name)
        for a in positional:
            if a.endswith("?"):
                s.add_argument(a[:-1], nargs="?")
            else:
                s.add_argument(a)
        for flag, kw in options.items():
            s.add_argument(f"--{flag}", **kw)
        s.set_defaults(fn=fn)

    add("create", cmd_create, "name", layout={"choices": ["auto", "new", "existing"], "default": "auto",
                                              "help": "existing = work in the repo already at the root "
                                                      "(auto-detected from project markers)"})
    add("next", cmd_next, "job")
    add("advance", cmd_advance, "job", "stage")
    add("approve", cmd_approve, "job")
    add("answer", cmd_answer, "job", file={"required": True})
    add("followup", cmd_followup, "job", file={"required": True})
    add("regate", cmd_regate, "job")
    add("package", cmd_package, "job")
    add("resume", cmd_resume, "job", "stage", file={"required": True})
    add("restore", cmd_restore, "job")
    add("reject", cmd_reject, "job", reason={"required": True})
    add("status", cmd_status, "job?")
    add("latest", cmd_latest)
    add("dashboard", cmd_dashboard)
    args = ap.parse_args()
    try:
        args.fn(args)
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        sys.exit(3)


if __name__ == "__main__":
    main()
