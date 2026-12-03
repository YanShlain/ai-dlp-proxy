"""Shared helpers for job.py (state machine) and checks.py (gate).

Folders per job:
  <root>/factory/jobs/<job>/   machine state: job.json, logs, caches   (state_dir)
  <root>/docs/<job>/           readable docs the agents write          (docs_dir)
  <root>                       the code, always at the workspace root  (code_root)
    layout "new":      a single service is the root itself; several services get one folder
                       each, named after the service (plus docker-compose.yml and e2e/ at the root)
    layout "existing": each service keeps the folder it already has (SERVICES entries carry it
                       as name:type@path), and the gate runs the repo's own commands from
                       docs/<job>/checks.json
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
CONFIG: dict[str, Any] = json.loads((SCRIPTS / "config.json").read_text(encoding="utf-8"))
IGNORE_DIRS: set[str] = set(CONFIG["ignore_dirs"])
IGNORE_SUFFIXES: tuple[str, ...] = tuple(CONFIG["ignore_file_suffixes"])  # runtime data, not source
CHECKS_FILE = "checks.json"  # existing layout only: the repo's own gate commands


def state_dir(root: Path, job_id: str) -> Path:
    return root / str(CONFIG["state_dir"]) / job_id


def docs_dir(root: Path, job_id: str) -> Path:
    return root / str(CONFIG["docs_dir"]) / job_id


def is_existing(job: dict[str, Any]) -> bool:
    return job.get("layout") == "existing"


def code_root(root: Path, job: dict[str, Any]) -> Path:
    """Where the job's code lives: always the workspace root (the repo is the project)."""
    return root


def svc_dir(root: Path, job: dict[str, Any], svc: dict[str, str]) -> Path:
    return (code_root(root, job) / svc.get("path", svc["name"])).resolve()


def round_dir(root: Path, job: dict[str, Any], n: int | None = None) -> Path:
    return docs_dir(root, job["id"]) / "rounds" / str(n if n is not None else job["round"])


def kind_cfg(job: dict[str, Any]) -> dict[str, Any]:
    cfg: dict[str, Any] = CONFIG["kinds"][job.get("kind") or "backend"]
    return cfg


def services(job: dict[str, Any]) -> list[dict[str, str]]:
    """[{name, type[, path]}] from intake's SERVICES line; empty until intake is accepted."""
    svcs: list[dict[str, str]] = job.get("services") or []
    return svcs


def owner(root: Path, job: dict[str, Any], path: Path) -> str | None:
    """The service whose folder holds path; the deepest folder wins (a service at '.' owns the rest)."""
    p = path.resolve()
    best: tuple[int, str] | None = None
    for s in services(job):
        d = svc_dir(root, job, s)
        if p == d or d in p.parents:
            depth = len(d.parts)
            if best is None or depth > best[0]:
                best = (depth, s["name"])
    return best[1] if best else None


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def first_line(path: Path) -> str:
    if not path.exists():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            return line.strip()
    return ""


def header_value(path: Path, key: str) -> str:
    if not path.exists():
        return ""
    m = re.search(rf"^{re.escape(key)}:\s*(.+)$", path.read_text(encoding="utf-8"), re.M)
    return m.group(1).strip() if m else ""


def walk_files(base: Path) -> list[Path]:
    """All files under base, skipping dependency/build/cache folders."""
    out: list[Path] = []
    if not base.exists():
        return out
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base).parts
        if any(part in IGNORE_DIRS for part in rel[:-1]) or not p.is_file() or p.name.endswith(IGNORE_SUFFIXES):
            continue
        out.append(p)
    return out


def code_files(root: Path, job: dict[str, Any]) -> list[Path]:
    """The job's source files. The factory's own docs are not source: docs/<job>/ and the root
    README.md / AGENTS.md / CLAUDE.md change after the gate."""
    files = walk_files(code_root(root, job))
    dd = docs_dir(root, job["id"]).resolve()
    root_docs = {(root / n).resolve() for n in CONFIG["root_doc_files"]}
    return [p for p in files if dd not in p.resolve().parents and p.resolve() not in root_docs]


BUILDER_TESTS = "builder"  # tests/builder/: the builder's own unit tests, not locked


def is_test_file(path: Path, svc_type: str) -> bool:
    """A locked acceptance test (path relative to its service folder)."""
    if svc_type == "python":
        parts = path.parts
        return path.suffix == ".py" and "tests" in parts and BUILDER_TESTS not in parts[parts.index("tests"):-1]
    return bool(re.search(r"\.test\.tsx?$", path.name))


def e2e_files(root: Path, job: dict[str, Any]) -> list[Path]:
    """Browser tests of the whole running app (new fullstack jobs; an existing repo runs its own)."""
    if is_existing(job) or job.get("kind") != "fullstack":
        return []
    return [p for p in walk_files(code_root(root, job) / "e2e") if p.suffix == ".py"]


def test_files(root: Path, job: dict[str, Any]) -> list[Path]:
    files: dict[Path, None] = dict.fromkeys(e2e_files(root, job))
    for s in services(job):
        base = svc_dir(root, job, s)
        for p in walk_files(base):
            if is_test_file(p.relative_to(base), s["type"]) and owner(root, job, p) == s["name"]:
                files[p] = None
    return list(files)


def manifest(root: Path, files: list[Path]) -> dict[str, str]:
    base = root.resolve()
    return {p.resolve().relative_to(base).as_posix(): sha256(p) for p in files}


def manifest_sha(m: dict[str, str]) -> str:
    blob = "\n".join(f"{k} {v}" for k, v in sorted(m.items()))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def tests_sha(root: Path, job: dict[str, Any]) -> str:
    m = manifest(root, [p for p in test_files(root, job) if p.exists()])
    if is_existing(job):  # the gate commands are locked together with the tests
        m[CHECKS_FILE] = sha256(docs_dir(root, job["id"]) / CHECKS_FILE)
    return manifest_sha(m)


def source_sha(root: Path, job: dict[str, Any]) -> str:
    """Hash of every source file of the job (dependency and cache folders excluded)."""
    return manifest_sha(manifest(root, code_files(root, job)))


def _lang(p: Path) -> str:
    return "python" if p.suffix == ".py" else "ts" if p.suffix in (".ts", ".tsx") else ""


def forbidden_counts(root: Path, files: list[Path]) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = {}
    for p in files:
        lang = _lang(p)
        if not lang:
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        counts = {pat: text.count(pat) for pat in CONFIG["forbidden_patterns"][lang] if pat in text}
        if counts:
            out[p.resolve().relative_to(root.resolve()).as_posix()] = counts
    return out


# ---------------------------------------------------------------- existing-repo baselines
# baseline.json (written once, at create): every source file's hash and the suppressions that
#   were already there. Pre-existing suppressions are the repo's business; only new ones fail.
# version.json (at create and at every followup): file hashes at the start of this version, so
#   the red phase can tell this version's new or changed tests from the ones already passing.

def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def write_baseline(root: Path, job: dict[str, Any], first: bool) -> None:
    files = code_files(root, job)
    sd = state_dir(root, job["id"])
    snap = {"files": manifest(root, files)}
    if first:
        (sd / "baseline.json").write_text(
            json.dumps({**snap, "forbidden": forbidden_counts(root, files)}, indent=1), encoding="utf-8")
    (sd / "version.json").write_text(json.dumps(snap, indent=1), encoding="utf-8")


def changed_since(root: Path, job: dict[str, Any], files: list[Path], which: str) -> list[Path]:
    """The files that are new or changed since 'baseline' (job start) or 'version' (this version's start)."""
    before: dict[str, str] = _read_json(state_dir(root, job["id"]) / f"{which}.json").get("files", {})
    base = root.resolve()
    return [p for p in files if before.get(p.resolve().relative_to(base).as_posix()) != sha256(p)]


def forbidden_hits(root: Path, job: dict[str, Any]) -> list[str]:
    """Suppressions and skipped tests in the job's source files (existing repo: only new ones)."""
    now = forbidden_counts(root, code_files(root, job))
    before: dict[str, dict[str, int]] = (
        _read_json(state_dir(root, job["id"]) / "baseline.json").get("forbidden", {}) if is_existing(job) else {})
    return [f"{rel}: {pat}" for rel, counts in now.items() for pat, n in counts.items()
            if n > before.get(rel, {}).get(pat, 0)]


# ---------------------------------------------------------------- approved docs
# Each doc is locked when its stage is left: hash in job.json, copy in <state>/locked/.

LOCKED_DOCS: dict[str, tuple[str, ...]] = {
    "approve-plan": ("brief.md", "requirements.md", "plan.md"),
    "spec": ("design.md", "workplan.md"),
    "tests": ("tests.md",),
}


def lock_docs(root: Path, job: dict[str, Any], stage: str) -> None:
    keep = state_dir(root, job["id"]) / "locked"
    keep.mkdir(exist_ok=True)
    for name in LOCKED_DOCS[stage]:
        src = docs_dir(root, job["id"]) / name
        if src.exists():
            (keep / name).write_bytes(src.read_bytes())
            job.setdefault("docs_lock", {})[name] = sha256(src)


def changed_docs(root: Path, job: dict[str, Any]) -> list[str]:
    """Locked docs that differ from their locked copy. The current stage's own docs may change."""
    lock: dict[str, str] = job.get("docs_lock", {})
    return [n for n, sha in lock.items() if n not in LOCKED_DOCS.get(job["stage"], ())
            and sha256(docs_dir(root, job["id"]) / n) != sha]


def pick_python(root: Path) -> str:
    """The workspace's .venv Python if it has ruff, mypy and pytest; else the global one."""
    for venv_py in (root / ".venv" / "Scripts" / "python.exe", root / ".venv" / "bin" / "python"):
        if venv_py.exists():
            probe = subprocess.run(
                [str(venv_py), "-c", "import importlib.util as u, sys; "
                 "sys.exit(any(u.find_spec(m) is None for m in ('ruff', 'mypy', 'pytest')))"],
                capture_output=True)
            if probe.returncode == 0:
                return str(venv_py)
    return sys.executable


def write_file_list(root: Path, job_id: str) -> None:
    """factory/jobs/<job>/files.json: the job's source files relative to its code root, for the dashboard.

    The dashboard can't rely on directory listings: http.server serves a folder's index.html
    instead of listing it.
    """
    job = load_job(root, job_id)
    if job is None:
        return
    cr = code_root(root, job)
    files = [p.relative_to(cr).as_posix() for p in code_files(root, job)
             if not p.name.endswith(("lock.json", ".lock"))]
    out = state_dir(root, job_id) / "files.json"
    if out.parent.exists():
        out.write_text(json.dumps(files), encoding="utf-8")


def load_job(root: Path, job_id: str) -> dict[str, Any] | None:
    p = state_dir(root, job_id) / "job.json"
    if not p.exists():
        return None
    data: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
    return data
