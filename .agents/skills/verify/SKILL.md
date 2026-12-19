---
name: verify
description: >-
  End-to-end verification runbook for llm-loop-coder from a fresh clone without external
  API calls or real secrets. Runs scripts/check.sh, smoke-tests real CLI subcommands and
  install.sh in isolated temp directories, and checks intentional failure paths. Use
  before opening a PR or claiming a change in llm-loop-coder is verified.
---

# Verify llm-loop-coder

Run real end-to-end checks on `llm-loop-coder` from a clean environment without calling external LLM APIs or touching user `~/.local/bin` / `~/.gemini` files.

## 1. Run Canonical Checks

```bash
bash scripts/check.sh
```

All steps (`python >= 3.11`, `py_compile`, `shell syntax`, `agents json`, `pytest`) must pass with exit code `0`.

## 2. End-to-End CLI Smoke & Negative Cases (Isolated Temp Dir)

Run the following in a temporary directory and remove it afterward:

```bash
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# 2a. Help & basic command invocation
./bin/llm-loop --help >/dev/null

# 2b. Fresh git repo: init + home
REPO="$TMP/demo-repo"
HOME_DIR="$TMP/home"
mkdir -p "$REPO" "$HOME_DIR"
git -C "$REPO" init -q
git -C "$REPO" config user.email test@example.com
git -C "$REPO" config user.name test
printf 'test:\n\t@true\n' > "$REPO/Makefile"
git -C "$REPO" add Makefile && git -C "$REPO" commit -qm init

(cd "$REPO" && HOME="$HOME_DIR" "$PWD/bin/llm-loop" init)
test -f "$REPO/.llm-loop.toml"
grep -q 'check_cmd = "make test"' "$REPO/.llm-loop.toml"
(cd "$REPO" && HOME="$HOME_DIR" "$PWD/bin/llm-loop" home) >/dev/null

# 2c. Intentional error case: missing check_cmd must fail with exit code 64
REPO_BAD="$TMP/bad-repo"
mkdir -p "$REPO_BAD"
git -C "$REPO_BAD" init -q
git -C "$REPO_BAD" config user.email test@example.com
git -C "$REPO_BAD" config user.name test
touch "$REPO_BAD/a.txt"
git -C "$REPO_BAD" add a.txt && git -C "$REPO_BAD" commit -qm init
printf 'check_cmd = ""\n' > "$REPO_BAD/.llm-loop.toml"

set +e
(cd "$REPO_BAD" && HOME="$HOME_DIR" "$PWD/bin/llm-loop" run "noop" 2>"$TMP/bad.err")
RC=$?
set -e
test "$RC" -eq 64

# 2d. Installer round-trip into isolated dirs (without touching real $HOME)
LLM_LOOP_BIN_DIR="$TMP/bin" LLM_LOOP_SKILLS_DIR="$TMP/skills" ./install.sh
test -L "$TMP/bin/llm-loop"
test -L "$TMP/skills/llm-loop"
test -L "$TMP/skills/llm-loop-epic"
LLM_LOOP_BIN_DIR="$TMP/bin" LLM_LOOP_SKILLS_DIR="$TMP/skills" ./install.sh --uninstall
test ! -e "$TMP/bin/llm-loop"
```

## 3. Report

Include the exact commands run, exit codes (including the expected `64` on the negative test), and test counts from `bash scripts/check.sh`. If anything is slow or flaky, report it explicitly.
