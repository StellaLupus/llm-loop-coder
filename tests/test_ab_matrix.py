import importlib.machinery
import importlib.util
import json
import os
import stat
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
AB_MATRIX_PATH = ROOT / "tools" / "ab_matrix.py"


def load_ab():
    loader = importlib.machinery.SourceFileLoader("ab_matrix_test_mod", str(AB_MATRIX_PATH))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod


ab = load_ab()


def make_git_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=path, check=True)
    (path / "a.txt").write_text("v1\n")
    subprocess.run(["git", "add", "a.txt"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=path, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path, text=True).strip()


def test_parse_model_spec():
    assert ab.parse_model_spec("agy:gemini-4-neon-medium") == ("agy", "gemini-4-neon-medium")
    assert ab.parse_model_spec("agy") == ("agy", "")
    assert ab.parse_model_spec("claude:claude-sonnet-5-5-high") == ("claude", "claude-sonnet-5-5-high")
    assert ab.parse_model_spec("opencode:alibaba-token-plan/glm-5.3") == ("opencode", "alibaba-token-plan/glm-5.3")
    assert ab.parse_model_spec("alibaba-token-plan/qwen4-max") == ("opencode", "alibaba-token-plan/qwen4-max")
    for bad in ("bare-unknown-model", "opencode", "opencode:no-slash"):
        with pytest.raises(ValueError):
            ab.parse_model_spec(bad)


def test_clean_child_env_strips_session_vars_and_adds_git_guard(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "secret")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "secret")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("OPENCODE_CONFIG_CONTENT", "{}")
    monkeypatch.setenv("LLM_LOOP_IMPL_MODEL", "leak")

    env = ab.clean_child_env(tmp_path, strip_llm_loop=True, git_guard=tmp_path / "guard")
    for k in ("ANTIGRAVITY_CSRF_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDECODE",
              "OPENCODE_CONFIG_CONTENT", "LLM_LOOP_IMPL_MODEL"):
        assert k not in env
    assert env["PATH"].startswith(str(tmp_path / "guard") + os.pathsep)


def test_blind_order_deterministic_and_bijective():
    cands = ["neon-medium", "helium-medium", "helium-high", "hydrogen-medium", "hydrogen-high"]
    o1 = ab.blind_order(cands, "salt1", "impl", "task-1")
    o2 = ab.blind_order(cands, "salt1", "impl", "task-1")
    assert o1 == o2
    assert [lab for lab, _ in o1] == ["A", "B", "C", "D", "E"]
    assert set(cid for _, cid in o1) == set(cands)


def test_parse_judge_output_impl_ties_and_trailing_prose():
    # F6: trailing prose after RANKING must not pull stray letters, and WINNER: A = B -> tie
    text = """Краткий разбор:
**SCORES**: A=7, B=9, C=7
- ISSUES: A=2, B=0, C=2
`RANKING`: B > A — C missed checks and I saw a bug
**WINNER:** A = B
CONFIDENCE: high
"""
    lmap = {"A": "neon-medium", "B": "helium-high", "C": "hydrogen-medium"}
    res = ab.parse_judge_output(text, lmap, "impl")
    assert res["winner"] == "tie"
    assert res["confidence"] == "high"
    assert res["ranking"] == [["helium-high"], ["neon-medium"]]
    assert res["ranks"] == {"helium-high": 1.0, "neon-medium": 2.0}


def test_parse_judge_output_review():
    text = """Проверка находок:
REAL_MAJOR: A=1, B=0, C=2
REAL_MINOR: A=2, B=1, C=3
FALSE: A=0, B=2, C=0
SCORES: A=7.5, B=4, C=9.5
RANKING: C > A > B
WINNER: C
CONFIDENCE: medium
"""
    lmap = {"A": "neon-high", "B": "helium-high", "C": "helium-xhigh"}
    res = ab.parse_judge_output(text, lmap, "review")
    assert res["winner"] == "helium-xhigh"
    assert res["real_major"] == {"neon-high": 1, "helium-high": 0, "helium-xhigh": 2}
    assert res["real_minor"] == {"neon-high": 2, "helium-high": 1, "helium-xhigh": 3}
    assert res["false"] == {"neon-high": 0, "helium-high": 2, "helium-xhigh": 0}
    assert res["scores"]["helium-xhigh"] == 9.5


def test_compute_pairwise():
    judges = [
        {"ranks": {"a": 1.0, "b": 2.5, "c": 2.5}},
        {"ranks": {"b": 1.0, "a": 2.0, "c": 3.0}},
    ]
    pw = ab.compute_pairwise(judges, ["a", "b", "c"])
    assert pw["a"]["b"] == [1, 1, 0]
    assert pw["a"]["c"] == [2, 0, 0]
    assert pw["b"]["c"] == [1, 0, 1]


def test_apply_diff0_and_check_diff0_applies(tmp_path):
    repo = tmp_path / "repo"
    parent = make_git_repo(repo)
    (repo / "a.txt").write_text("v2\n")
    good_patch = tmp_path / "good.patch"
    good_patch.write_text(subprocess.check_output(["git", "diff"], cwd=repo, text=True))
    subprocess.run(["git", "checkout", "--", "a.txt"], cwd=repo, check=True)

    bad_patch = tmp_path / "bad.patch"
    bad_patch.write_text("--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-NONEXISTENT\n+v3\n")

    assert ab.check_diff0_applies(repo, parent, good_patch)[0] is True
    assert ab.check_diff0_applies(repo, parent, bad_patch)[0] is False
    # check_diff0_applies не трогает рабочее дерево
    assert (repo / "a.txt").read_text() == "v1\n"

    # apply_diff0 не откатывается молча при плохом патче
    with pytest.raises(RuntimeError, match="diff-0.patch не применился"):
        ab.apply_diff0(repo, parent, bad_patch)


def test_run_grouped_kills_process_group_on_timeout(tmp_path):
    pid_file = tmp_path / "child.pid"
    cmd = f"sleep 60 & echo $! > {pid_file}; wait"
    with pytest.raises(subprocess.TimeoutExpired):
        ab.run_grouped(cmd, cwd=tmp_path, env=os.environ.copy(), timeout_s=0.4, shell=True, grace_s=0.2)
    time.sleep(0.1)
    if pid_file.exists():
        child_pid = int(pid_file.read_text().strip())
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)


def test_run_opencode_readonly_timeout_argv_and_format_nudge(tmp_path, monkeypatch):
    dl = ab.load_dl()
    # F1: защита от превышения argv 128KB
    with pytest.raises(RuntimeError, match="превышает лимит argv"):
        ab.run_opencode_readonly(dl, "x" * (ab.OPENCODE_MAX_PROMPT_BYTES + 10), tmp_path, "p/m", tmp_path / "r.jsonl", 5, "big")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    retired = []
    monkeypatch.setattr(dl, "retire_session", lambda sid: retired.append(sid))

    # Зависший opencode должен убиваться по таймеру и чистить сессию
    hang_stub = fake_bin / "opencode"
    hang_stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, time\n"
        "print(json.dumps({'sessionID': 'ses-hang'}), flush=True)\n"
        "time.sleep(60)\n"
    )
    hang_stub.chmod(hang_stub.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{fake_bin}:{os.environ['PATH']}")
    with pytest.raises(RuntimeError, match="таймаут"):
        ab.run_opencode_readonly(dl, "hi", tmp_path, "p/m", tmp_path / "hang.jsonl", 0.5, "hang")
    assert retired == ["ses-hang"]

    # F5: симметричный догон формата для opencode через --session
    calls_log = tmp_path / "oc-calls.jsonl"
    ok_stub = fake_bin / "opencode"
    ok_stub.write_text(f"""#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
with open({str(calls_log)!r}, "a") as f:
    f.write(json.dumps(args) + "\\n")
if "--session" in args:
    txt = "COVERAGE: full\\nNONBLOCKING: none\\nVERDICT: APPROVE"
else:
    txt = "Находок нет."
print(json.dumps({{"sessionID": "ses-1", "part": {{"type": "text", "messageID": "m1", "text": txt}}}}))
print(json.dumps({{"sessionID": "ses-1", "part": {{"type": "step-finish", "cost": 0.01, "tokens": {{"input": 50, "output": 10}}}}}}))
""")
    ok_stub.chmod(ok_stub.stat().st_mode | stat.S_IEXEC)
    text, meta = ab.run_readonly_model(dl, "opencode:p/m", "REV", tmp_path, tmp_path / "oc.jsonl", 10, "t", nudge_review=True)
    assert "VERDICT: APPROVE" in text and meta["format_nudged"] is True
    assert meta["tokens"]["input"] == 100
    calls = [json.loads(l) for l in calls_log.read_text().splitlines()]
    assert len(calls) == 2 and "--session" in calls[1] and "ses-1" in calls[1]


def test_run_agy_readonly_with_stub_and_format_nudge(tmp_path, monkeypatch):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    calls_log = tmp_path / "calls.jsonl"
    stub = fake_bin / "agy"
    stub.write_text(f"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open({str(calls_log)!r}, "a") as f:
    f.write(json.dumps({{"args": args, "path": os.environ.get("PATH", "")}}) + "\\n")
if "--conversation" in args:
    resp = "COVERAGE: full\\nNONBLOCKING: none\\nVERDICT: APPROVE"
    usage = {{"input_tokens": 150, "output_tokens": 30, "thinking_tokens": 10}}
else:
    resp = "Находок нет, код чистый."
    usage = {{"input_tokens": 100, "output_tokens": 20, "thinking_tokens": 5}}
print(json.dumps({{"event": "result", "result": {{"status": "SUCCESS", "response": resp, "conversation_id": "conv-42", "usage": usage}}}}))
""")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{fake_bin}:{os.environ['PATH']}")

    dl = ab.load_dl()
    text, meta = ab.run_readonly_model(
        dl, "agy:gemini-helium-xhigh", "REVIEW THIS", tmp_path, tmp_path / "raw.json", 30, "t-rev", nudge_review=True
    )
    assert "VERDICT: APPROVE" in text and meta["format_nudged"] is True
    assert meta["tokens"]["input"] == 150
    calls = [json.loads(l) for l in calls_log.read_text().splitlines()]
    assert len(calls) == 2 and "--sandbox" in calls[0]["args"]
    # F3: git_guard_dir должен быть в начале PATH
    assert calls[0]["path"].startswith(str(dl.git_guard_dir()) + os.pathsep)


def test_run_impl_cell_continue_merges_metrics_and_isolates_env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    parent = make_git_repo(repo)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    captured = tmp_path / "env.json"
    stub = fake_bin / "llm-loop"
    stub.write_text(f"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if "--continue" not in args:
    Path({str(captured)!r}).write_text(json.dumps({{
        "argv": args,
        "LLM_LOOP_IMPL_MODEL": os.environ.get("LLM_LOOP_IMPL_MODEL"),
        "LLM_LOOP_ESCALATE_MODEL": os.environ.get("LLM_LOOP_ESCALATE_MODEL"),
        "LLM_LOOP_REVIEW_TRANSPORT": os.environ.get("LLM_LOOP_REVIEW_TRANSPORT"),
        "LLM_LOOP_REVIEW_MODEL": os.environ.get("LLM_LOOP_REVIEW_MODEL"),
        "LLM_LOOP_REVIEW_MODELS": os.environ.get("LLM_LOOP_REVIEW_MODELS"),
        "LLM_LOOP_GATE_REVIEW_MODELS": os.environ.get("LLM_LOOP_GATE_REVIEW_MODELS"),
        "LLM_LOOP_REUSE_GREEN_CHECKS": os.environ.get("LLM_LOOP_REUSE_GREEN_CHECKS"),
        "LLM_LOOP_CHECK_CMD": os.environ.get("LLM_LOOP_CHECK_CMD"),
    }}))
    Path("a.txt").write_text("v2\\n")
    rdir = Path(os.environ["LLM_LOOP_HOME"]) / "run1"
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "result.json").write_text(json.dumps({{
        "status": "INFRA", "checks_rc": 0, "rounds": 0, "check_fixes": 1,
        "timings": {{"impl": 40.0, "checks": 5.0}},
        "tokens": {{"input": 500, "output": 100, "reasoning": 50, "cache_read": 0, "cache_write": 0}},
        "executor_tokens": {{"input": 500, "output": 100, "reasoning": 50, "cache_read": 0, "cache_write": 0}},
        "reason": "timeout on review",
    }}))
    (rdir / "diff-0.patch").write_text("diff0")
    print(f"artifacts: {{rdir}}")
else:
    rdir = Path(os.environ["LLM_LOOP_HOME"]) / "run2"
    rdir.mkdir(parents=True, exist_ok=True)
    (rdir / "result.json").write_text(json.dumps({{
        "status": "PASS", "checks_rc": 0, "rounds": 1, "check_fixes": 0,
        "timings": {{"impl": 0.0, "review": 15.0}},
        "verdicts": [{{"step": "review-1", "verdict": "APPROVE", "coverage": "full"}}],
        "diff_bytes": 42,
        "tokens": {{"input": 200, "output": 40, "reasoning": 10, "cache_read": 0, "cache_write": 0}},
        "review_tokens": {{"input": 200, "output": 40, "reasoning": 10, "cache_read": 0, "cache_write": 0}},
        "reason": "ok",
    }}))
    (rdir / "review-1.md").write_text("COVERAGE: full\\nVERDICT: APPROVE\\n")
    print(f"artifacts: {{rdir}}")
""")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("LLM_LOOP_BIN", str(stub))
    monkeypatch.setenv("LLM_LOOP_REVIEW_MODEL", "stale-from-shell")

    out_dir = tmp_path / "out"
    suite = {
        "impl": {"review_transport": "agy", "rounds": 2},
        "cargo_target_root": tmp_path / "cargo",
    }
    task = {
        "id": "t1", "repo_path": repo, "parent": parent, "stack": "Test",
        "task_text": "change a.txt",
        "orig": {"args": {"scope": ["a.txt"], "unlock": []}, "check_cmd": "pytest -q"},
    }
    cand = {"id": "helium-medium", "model": "agy:gemini-helium-medium"}
    meta = ab.run_impl_cell(task, cand, suite, repo, {}, out_dir / "impl" / "t1" / "helium-medium", out_dir)
    # F5: метрики первой попытки не потерялись при --continue
    assert meta["status"] == "PASS"
    assert meta["impl_s"] == 40.0 and meta["review_s"] == 15.0
    assert meta["check_fixes"] == 1 and meta["first_check_fixes"] == 1
    assert meta["tokens"]["input"] == 700
    assert (out_dir / "impl" / "t1" / "helium-medium" / "diff-0.patch").read_text() == "diff0"

    env_seen = json.loads(captured.read_text())
    assert env_seen["LLM_LOOP_ESCALATE_MODEL"] == "agy:gemini-helium-medium"
    assert env_seen["LLM_LOOP_REVIEW_MODEL"] == ""  # не утекло из shell / ~/.config
    assert env_seen["LLM_LOOP_REVIEW_MODELS"] == ""
    assert env_seen["LLM_LOOP_GATE_REVIEW_MODELS"] == ""
    assert env_seen["LLM_LOOP_CHECK_CMD"] == "pytest -q"


def test_manifest_validation_and_report_and_judge_skips(tmp_path, monkeypatch):
    # F8: проверка запрета небезопасных id и .. в symlink_ignored
    bad_m = tmp_path / "bad.toml"
    bad_m.write_text('[[tasks]]\nid = "../evil"\nrepo = "/tmp/x"\nrun = "r1"\n')
    with pytest.raises(ValueError, match="task id"):
        ab.load_manifest(bad_m)

    bad_rel = tmp_path / "bad_rel.toml"
    bad_rel.write_text('[[repos]]\nrepo = "/tmp/x"\nsymlink_ignored = ["../secret"]\n[[tasks]]\nid = "t1"\nrepo = "/tmp/x"\nrun = "r1"\n')
    with pytest.raises(ValueError, match="symlink_ignored"):
        ab.load_manifest(bad_rel)

    # Корректный манифест + проверка report (INFRA не в ok_rows, идентичный diff не увеличивает judge_calls)
    repo = tmp_path / "repo"
    parent = make_git_repo(repo)
    jdir = tmp_path / "journal" / "r1"
    jdir.mkdir(parents=True)
    (jdir / "task.md").write_text("Task referencing /home/nonexistent/file.md.\n")
    (jdir / "result.json").write_text(json.dumps({"commit": parent, "head": parent, "args": {}}))
    # commit^ нужен для resolve_task -> сделаем второй коммит
    (repo / "a.txt").write_text("v2\n")
    subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "second"], cwd=repo, check=True)
    c2 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    (jdir / "result.json").write_text(json.dumps({"commit": c2, "head": parent, "args": {}}))
    monkeypatch.setattr(ab, "journal_of", lambda r: tmp_path / "journal")

    manifest = tmp_path / "suite.toml"
    manifest.write_text(f"""
name = "demo"
worktree_root = "{tmp_path / 'wt'}"
[impl]
[[impl.candidates]]
id = "m1"
model = "agy:gemini-4-neon-medium"
[[impl.candidates]]
id = "m2"
model = "agy:gemini-helium-high"
[[tasks]]
id = "t1"
repo = "{repo}"
run = "r1"
stack = "Test"
phases = ["impl"]
[[tasks]]
id = "t2"
repo = "{repo}"
run = "r1"
stack = "Test"
phases = ["impl"]
""")
    suite = ab.load_manifest(manifest)
    # F11: хвостовая точка снята с missing_refs
    rt = ab.resolve_task(suite["tasks"][0])
    assert rt["missing_refs"] == ["/home/nonexistent/file.md"]

    out = tmp_path / "out"
    out.mkdir()
    # t1: идентичные diff (не должен падать и должен дать ничью с ranks без judge_calls); t2: вообще нет каталога (не падать!)
    for cid in ("m1", "m2"):
        d = out / "impl" / "t1" / cid
        d.mkdir(parents=True)
        (d / "final.patch").write_text("diff --git a/a.txt b/a.txt\n+same\n")
        (d / "meta.json").write_text(json.dumps({"status": "PASS", "checks_rc": 0, "rounds": 0, "check_fixes": 0, "impl_s": 10.0, "wall_s": 12.0}))
    # Запустим cmd_judge: t1 -> auto-tie с ranks, t2 -> пропущена БЕЗ краша и БЕЗ создания judge.json
    ab.cmd_judge(SimpleNamespace(manifest=str(manifest), out=str(out), phase="impl", judge_model=None, tasks=None, timeout=None, force=False, dry_run=False))
    j1 = json.loads((out / "impl" / "t1" / "judge.json").read_text())
    assert j1["winner"] == "tie" and j1["ranks"] == {"m1": 1.5, "m2": 1.5}
    assert not (out / "impl" / "t2" / "judge.json").exists()

    # Добавим INFRA-ячейку на t2 и проверим, что INFRA не попадает в ok_rows и judge_calls == 0
    d_inf = out / "impl" / "t2" / "m1"
    d_inf.mkdir(parents=True)
    (d_inf / "meta.json").write_text(json.dumps({"status": "INFRA", "wall_s": 999.0, "impl_s": 0.0}))
    ab.build_report(suite, out)
    summ = json.loads((out / "summary.json").read_text())
    assert summ["phases"]["impl"]["candidates"]["m1"]["ok"] == 1
    assert summ["phases"]["impl"]["candidates"]["m1"]["failed"] == 1
    assert summ["phases"]["impl"]["judge_calls"] == 0
