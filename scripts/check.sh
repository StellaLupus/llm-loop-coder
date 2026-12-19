#!/usr/bin/env bash
# Единая точка проверки репозитория (локально, в Stop-хуке Antigravity, в llm-loop и в CI).
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

FAILED=()

run_step() {
    local name="$1"
    shift
    echo "==> $name"
    if ! "$@"; then
        FAILED+=("$name")
    fi
}

run_step "python >= 3.11" python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'
run_step "py_compile" python3 -m py_compile bin/llm-loop tools/*.py tests/*.py .agents/hooks/*.py
run_step "shell syntax" bash -c 'sh -n install.sh && bash -n scripts/check.sh'
run_step "agents json" python3 -c '
import json, pathlib
for rel in (".agents/hooks.json", ".agents/environment.json"):
    p = pathlib.Path(rel)
    if p.exists():
        json.loads(p.read_text(encoding="utf-8"))
'

if python3 -c 'import pytest' 2>/dev/null; then
    run_step "pytest" python3 -m pytest tests -q -p no:cacheprovider
else
    echo "pytest не установлен (установите: python3 -m pip install pytest)" >&2
    FAILED+=("pytest (missing)")
fi

if [ "${#FAILED[@]}" -gt 0 ]; then
    echo "" >&2
    echo "FAILED checks: ${FAILED[*]}" >&2
    exit 1
fi

echo "All checks passed."
