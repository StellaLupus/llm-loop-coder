#!/usr/bin/env python3
"""Antigravity PreToolUse safety hook: blocks edits to verification/review guardrails.

Antigravity user/workspace PreToolUse hooks fail open on non-zero exit or invalid JSON,
so this hook catches all internal errors and still exits 0 with {"decision": "deny"}.
Set AGY_UNLOCK_GUARDS=1 in the environment to intentionally edit protected guardrail files.
"""
import json
import os
import sys
from pathlib import Path

PROTECTED_FILES = frozenset({
    "REVIEW.md",
    "scripts/check.sh",
    ".agents/hooks.json",
    ".github/CODEOWNERS",
})
PROTECTED_DIRS = (
    ".agents/hooks",
    ".github/workflows",
    "tests/acceptance",
)


def emit(decision: str, reason: str = "") -> None:
    out = {"decision": decision}
    if reason:
        out["reason"] = reason
    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.exit(0)


def is_protected(rel_posix: str) -> bool:
    if rel_posix in PROTECTED_FILES:
        return True
    return any(rel_posix == d or rel_posix.startswith(d + "/") for d in PROTECTED_DIRS)


def main() -> None:
    if os.environ.get("AGY_UNLOCK_GUARDS") == "1":
        emit("allow")

    payload = json.load(sys.stdin)
    if not isinstance(payload, dict):
        emit("deny", "protect-checks: invalid hook payload (fail-closed)")

    tool_call = payload.get("toolCall")
    if not isinstance(tool_call, dict):
        emit("deny", "protect-checks: missing toolCall (fail-closed)")

    args = tool_call.get("args") or {}
    if not isinstance(args, dict):
        emit("deny", "protect-checks: invalid toolCall.args (fail-closed)")

    raw_path = args.get("Path") or args.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        emit("deny", "protect-checks: missing target Path (fail-closed)")

    repo_root = Path(payload.get("cwd") or Path(__file__).resolve().parents[2])
    repo_real = repo_root.resolve()
    target = Path(raw_path)
    if not target.is_absolute():
        target = repo_root / target

    candidates = []
    for base, p in ((repo_root, target), (repo_real, target.resolve())):
        try:
            candidates.append(p.relative_to(base).as_posix())
        except ValueError:
            pass

    for rel in candidates:
        if is_protected(rel):
            emit(
                "deny",
                f"Защищённый файл проверок/ревью ({rel}) нельзя менять автономно. "
                "Если нужно поправить проверки или правила, попросите пользователя "
                "(или запустите с AGY_UNLOCK_GUARDS=1).",
            )

    emit("allow")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001 — fail-closed by design
        emit("deny", f"protect-checks internal error (fail-closed): {exc}")
