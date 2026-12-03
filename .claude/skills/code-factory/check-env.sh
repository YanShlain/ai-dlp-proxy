#!/usr/bin/env bash
# Checks the tools the code factory needs. Run from the repo root: bash .claude/skills/code-factory/check-env.sh
failed=0
check() {  # label, fix, optional(0/1), command...
  local label=$1 fix=$2 optional=$3; shift 3
  if out=$("$@" 2>/dev/null | head -1) && [ -n "$out" ]; then
    printf 'ok       %-22s %s\n' "$label" "$out"
  elif [ "$optional" = 1 ]; then
    printf 'optional %-22s %s\n' "$label" "$fix"
  else
    printf 'MISSING  %-22s %s\n' "$label" "$fix"; failed=$((failed + 1))
  fi
}
PY=$(command -v python3 || command -v python)
check "python 3.12+" "install Python 3.12 or newer" 0 "$PY" -c "import sys; assert sys.version_info >= (3, 12); print(sys.version.split()[0])"
check "ruff, mypy, pytest" "python -m pip install --user ruff mypy pytest" 0 "$PY" -c "import ruff, mypy, pytest; print('installed')"
check "uv" "https://docs.astral.sh/uv/getting-started/installation/" 0 uv --version
check "node (full stack)" "install Node.js 20 or newer" 0 node --version
check "npm (full stack)" "comes with Node.js" 0 npm --version
check "git" "install Git" 0 git --version
check "docker (package check)" "start Docker Desktop" 1 docker info --format '{{.ServerVersion}}'
if [ "$failed" -gt 0 ]; then printf '\n%s required tool(s) missing.\n' "$failed"; exit 1; fi
printf '\nReady.\n'
