#!/usr/bin/env python3
"""Antigravity Stop hook: runs scripts/check.sh before allowing turn completion.

Opt-in via AGY_STOP_CHECK=1 (or ANTIGRAVITY_REMOTE=1) so local hooks never unexpectedly
execute project code outside the terminal sandbox. Follows Antigravity's Stop contract:
exits 0 and emits {"decision": "continue", "reason": "..."} on failure, or {} on pass.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

MAX_TAIL_LINES = 80
MAX_TAIL_CHARS = 8000


def emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.exit(0)


def counter_file(payload: dict) -> Path:
    conv = str(payload.get("rootConversationId") or payload.get("conversationId") or "default")
    art = payload.get("artifactDirectoryPath")
    if isinstance(art, str) and art.strip():
        scratch = Path(art) / "scratch"
        try:
            scratch.mkdir(parents=True, exist_ok=True)
            return scratch / ".agy-stop-check.tries"
        except OSError:
            pass
    digest = hashlib.sha256(conv.encode("utf-8")).hexdigest()[:16]
    return Path("/tmp") / f"agy-stop-check-{digest}.tries"


def read_tries(path: Path) -> int:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 0


def write_tries(path: Path, count: int) -> None:
    try:
        path.write_text(f"{count}\n", encoding="utf-8")
    except OSError:
        pass


def clear_tries(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def trim_output(text: str) -> str:
    lines = text.splitlines()
    tail = "\n".join(lines[-MAX_TAIL_LINES:])
    if len(tail) > MAX_TAIL_CHARS:
        tail = tail[-MAX_TAIL_CHARS:]
    return tail.strip()


def main() -> None:
    if os.environ.get("AGY_STOP_CHECK") != "1" and os.environ.get("ANTIGRAVITY_REMOTE") != "1":
        emit({})

    try:
        payload = json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        emit({})

    if not isinstance(payload, dict):
        emit({})

    if payload.get("terminationReason") != "NO_TOOL_CALL":
        emit({})
    if payload.get("fullyIdle") is not True:
        emit({})

    conv_id = payload.get("conversationId")
    root_id = payload.get("rootConversationId")
    if root_id and conv_id and root_id != conv_id:
        emit({})

    max_tries = int(os.environ.get("AGY_STOP_MAX_TRIES", "3"))
    cpath = counter_file(payload)
    exec_num = payload.get("executionNum")
    attempts = max(exec_num if isinstance(exec_num, int) else 0, read_tries(cpath))

    repo_root = Path(payload.get("cwd") or Path(__file__).resolve().parents[2])
    check_script = repo_root / "scripts" / "check.sh"
    if not check_script.is_file():
        clear_tries(cpath)
        emit({})

    proc = subprocess.run(
        ["bash", str(check_script)],
        cwd=str(repo_root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if proc.returncode == 0:
        clear_tries(cpath)
        emit({})

    next_attempt = attempts + 1
    if next_attempt > max_tries:
        clear_tries(cpath)
        emit({})

    write_tries(cpath, next_attempt)
    tail = trim_output(proc.stdout or "")
    reason = (
        f"scripts/check.sh failed (exit {proc.returncode}, attempt {next_attempt}/{max_tries}):\n"
        f"{tail}\n\n"
        "Fix the root cause and re-verify. Do not weaken tests or bypass checks; "
        "if a check itself is wrong or blocked by the environment, explain what is blocking you."
    )
    emit({"decision": "continue", "reason": reason})


if __name__ == "__main__":
    main()
