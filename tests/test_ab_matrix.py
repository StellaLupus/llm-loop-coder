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
    monkeypatch.setenv("LLM_LOOP_RUN", "1")
    monkeypatch.setenv("LLM_LOOP_ROLE", "epic")
    monkeypatch.setenv("LLM_LOOP_UNLOCK", '["Makefile"]')
    monkeypatch.setenv("LLM_LOOP_TURN", "stale-turn")

    # Без git_guard и без strip_llm_loop (warmup): контрактные переменные роли/unlock/turn всё равно очищены
    warmup_env = ab.clean_child_env(tmp_path)
    for k in ("ANTIGRAVITY_CSRF_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDECODE",
              "OPENCODE_CONFIG_CONTENT", "LLM_LOOP_RUN", "LLM_LOOP_ROLE",
              "LLM_LOOP_UNLOCK", "LLM_LOOP_TURN"):
        assert k not in warmup_env, k

    # С git_guard (read-only ревьюер/судья): выставляется роль reviewer без unlock/turn
    env = ab.clean_child_env(tmp_path, strip_llm_loop=True, git_guard=tmp_path / "guard")
    for k in ("ANTIGRAVITY_CSRF_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDECODE",
              "OPENCODE_CONFIG_CONTENT", "LLM_LOOP_IMPL_MODEL", "LLM_LOOP_UNLOCK", "LLM_LOOP_TURN"):
        assert k not in env, k
    assert env["LLM_LOOP_RUN"] == "1"
    assert env["LLM_LOOP_ROLE"] == "reviewer"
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


def load_tool_mod(rel_path, mod_name):
    loader = importlib.machinery.SourceFileLoader(mod_name, str(ROOT / rel_path))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod


def make_parallel_wave_fixture(tmp_path):
    """Создаёт репозиторий с параллельной волной H0 -> C1 (pkt-1) -> C2 (pkt-2) и журналом RUNS/wt/*/*."""
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    (repo / "a.txt").write_text("base\n")
    (repo / "f1.txt").write_text("orig1\n")
    (repo / "f2.txt").write_text("orig2\n")
    (repo / "tasks.md").write_text("- [ ] 1\n- [ ] 2\n")
    subprocess.run(["git", "add", "a.txt", "f1.txt", "f2.txt", "tasks.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "H0 base"], cwd=repo, check=True)
    h0 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    t_h0 = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=repo, text=True).strip()

    # Подготовим diff-0 и tree для pkt-2 на базе H0 (до посадки C1, чтобы diff-0 конфликтовал с C1 по tasks.md)
    (repo / "f2.txt").write_text("from pkt-2 final\n")
    (repo / "tasks.md").write_text("- [ ] 1\n- [x] 2\n")
    subprocess.run(["git", "add", "f2.txt", "tasks.md"], cwd=repo, check=True)
    diff0_pkt2 = subprocess.check_output(["git", "diff", "--cached"], cwd=repo, text=True)
    t_pkt2 = subprocess.check_output(["git", "write-tree"], cwd=repo, text=True).strip()
    subprocess.run(["git", "reset", "-q", "--hard", h0], cwd=repo, check=True)
    subprocess.run(["git", "clean", "-qfd"], cwd=repo, check=True)

    # Коммит C1 (pkt-1 поверх H0)
    (repo / "f1.txt").write_text("from pkt-1\n")
    (repo / "tasks.md").write_text("- [x] 1\n- [ ] 2\n")
    subprocess.run(["git", "add", "f1.txt", "tasks.md"], cwd=repo, check=True)
    diff0_pkt1 = subprocess.check_output(["git", "diff", "--cached"], cwd=repo, text=True)
    subprocess.run(["git", "commit", "-qm", "C1 pkt-1"], cwd=repo, check=True)
    c1 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    t_c1 = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=repo, text=True).strip()

    # Коммит C2 (линейная посадка pkt-2 поверх C1: H0 -> C1 -> C2)
    (repo / "f2.txt").write_text("from pkt-2 final\n")
    (repo / "tasks.md").write_text("- [x] 1\n- [x] 2\n")
    subprocess.run(["git", "add", "f2.txt", "tasks.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "C2 pkt-2"], cwd=repo, check=True)
    c2 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    jdir = tmp_path / "journal"
    # RUNS/wt/pkt-1/20261226-120000-pkt-1
    r1 = jdir / "wt" / "pkt-1" / "20261226-120000-pkt-1"
    r1.mkdir(parents=True)
    (r1 / "task.md").write_text("Implement pkt-1\n")
    (r1 / "impl.md").write_text("Done pkt-1\n")
    (r1 / "diff-0.patch").write_text(diff0_pkt1)
    (r1 / "review-1.md").write_text("COVERAGE: full\nNONBLOCKING: none\nVERDICT: APPROVE\n")
    (r1 / "result.json").write_text(json.dumps({
        "status": "PASS", "head": h0, "commit": c1, "base_tree": t_h0, "tree": t_c1,
        "rounds": 0, "check_fixes": 0, "diff_bytes": len(diff0_pkt1),
        "timings": {"impl": 10.0, "checks": 2.0, "review": 5.0},
        "verdicts": [{"step": "review-1", "verdict": "APPROVE", "coverage": "full"}],
        "args": {"scope": ["f1.txt", "tasks.md"], "unlock": []},
    }))

    # RUNS/wt/pkt-2/20261226-120100-pkt-2 (OPEN) -> 20261226-120500-pkt-2 (--continue -> PASS, commit=C2)
    r2_open = jdir / "wt" / "pkt-2" / "20261226-120100-pkt-2"
    r2_open.mkdir(parents=True)
    (r2_open / "task.md").write_text("Implement pkt-2\n")
    (r2_open / "impl.md").write_text("First try pkt-2\n")
    (r2_open / "diff-0.patch").write_text(diff0_pkt2)
    (r2_open / "review-1.md").write_text("**F1 (major)** fix\nCOVERAGE: full\nVERDICT: CHANGES_REQUESTED\n")
    (r2_open / "result.json").write_text(json.dumps({
        "status": "OPEN", "head": h0, "commit": None,
        "rounds": 1, "check_fixes": 0, "diff_bytes": len(diff0_pkt2),
        "timings": {"impl": 20.0, "checks": 3.0, "review": 6.0},
        "verdicts": [{"step": "review-1", "verdict": "CHANGES_REQUESTED", "coverage": "full"}],
        "args": {"scope": ["f2.txt", "tasks.md"], "unlock": []},
    }))

    r2_pass = jdir / "wt" / "pkt-2" / "20261226-120500-pkt-2"
    r2_pass.mkdir(parents=True)
    (r2_pass / "task.md").write_text("Implement pkt-2\n")
    (r2_pass / "impl.md").write_text("Continued pkt-2\n")
    (r2_pass / "diff-0.patch").write_text(diff0_pkt2)
    (r2_pass / "review-1.md").write_text("COVERAGE: full\nNONBLOCKING: none\nVERDICT: APPROVE\n")
    (r2_pass / "result.json").write_text(json.dumps({
        "status": "PASS", "continued_from": r2_open.name,
        "head": h0, "commit": c2, "base_tree": t_h0, "tree": t_pkt2,
        "rounds": 0, "check_fixes": 0, "diff_bytes": len(diff0_pkt2),
        "timings": {"impl": 15.0, "checks": 2.0, "review": 4.0},
        "verdicts": [{"step": "review-1", "verdict": "APPROVE", "coverage": "full"}],
        "args": {"scope": ["f2.txt", "tasks.md"], "unlock": []},
    }))

    return {
        "repo": repo, "jdir": jdir,
        "h0": h0, "c1": c1, "c2": c2, "t_h0": t_h0, "t_c1": t_c1, "t_pkt2": t_pkt2,
        "r1": r1, "r2_open": r2_open, "r2_pass": r2_pass,
    }


def test_ab_replay_parallel_wave_items_runs_and_orig_patch(tmp_path, monkeypatch):
    fx = make_parallel_wave_fixture(tmp_path)
    ar = load_tool_mod("tools/ab_replay.py", "ab_replay_test_mod")

    # load_items по диапазону H0..C2 находит оба запуска в RUNS/wt/*/* и раскручивает цепочку --continue
    items = ar.load_items(fx["repo"], fx["jdir"], fx["h0"], fx["c2"])
    assert len(items) == 2
    it1, it2 = items
    assert it1["commit"] == fx["c1"] and it1["parent"] == fx["h0"]
    assert it2["commit"] == fx["c2"]
    assert it2["parent"] == fx["h0"]
    assert it2["commit_parent"] == fx["c1"]
    assert it2["run_dir"] == fx["r2_open"]
    assert it2["orig"]["status"] == "OPEN"
    assert it2["last"]["status"] == "PASS" and it2["last"]["commit"] == fx["c2"]

    # load_runs по полному имени первого запуска (OPEN -> --continue -> C2) и по короткому имени слота pkt-2
    by_full = ar.load_runs(fx["repo"], fx["jdir"], [fx["r2_open"].name])
    assert len(by_full) == 1
    assert by_full[0]["commit"] == fx["c2"] and by_full[0]["parent"] == fx["h0"]
    assert by_full[0]["commit_parent"] == fx["c1"] and by_full[0]["last"]["commit"] == fx["c2"]

    by_slot = ar.load_runs(fx["repo"], fx["jdir"], ["pkt-2"])
    assert len(by_slot) == 1
    assert by_slot[0]["commit"] == fx["c2"] and by_slot[0]["parent"] == fx["h0"]
    assert by_slot[0]["commit_parent"] == fx["c1"] and by_slot[0]["run_dir"] == fx["r2_pass"]

    # replay_item с --no-judge: база переигровки H0 (f1.txt нет), orig_patch содержит только pkt-2 без C1
    wt = tmp_path / "wt-replay"
    subprocess.run(["git", "worktree", "add", "-q", "--detach", str(wt), fx["h0"]], cwd=fx["repo"], check=True)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    seen_files = tmp_path / "seen.json"
    stub = fake_bin / "llm-loop"
    stub.write_text(f"""#!/usr/bin/env python3
import json, os
from pathlib import Path
Path({str(seen_files)!r}).write_text(json.dumps({{"f1": Path("f1.txt").read_text(), "tasks": Path("tasks.md").read_text()}}))
Path("f2.txt").write_text("candidate impl\\n")
rdir = Path(os.environ["LLM_LOOP_HOME"]) / "cand-run"
rdir.mkdir(parents=True, exist_ok=True)
(rdir / "result.json").write_text(json.dumps({{
    "status": "PASS", "rounds": 0, "check_fixes": 0, "diff_bytes": 10,
    "timings": {{"impl": 1.0, "checks": 1.0}}, "verdicts": [{{"verdict": "APPROVE", "coverage": "full"}}],
    "reason": "ok",
}}))
print(f"artifacts: {{rdir}}")
""")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    out = tmp_path / "out-replay"
    out.mkdir()
    env = {**os.environ, "PATH": f"{fake_bin}:{os.environ['PATH']}", "LLM_LOOP_HOME": str(tmp_path / "ab-home")}
    args = SimpleNamespace(no_judge=True)

    ar.replay_item(1, it2, args, wt, env, out)
    seen = json.loads(seen_files.read_text())
    assert seen["f1"] == "orig1\n" and seen["tasks"] == "- [ ] 1\n- [ ] 2\n"
    orig_patch_tree = (out / "orig-01.patch").read_text()
    assert "f2.txt" in orig_patch_tree and "from pkt-2 final" in orig_patch_tree
    assert "f1.txt" not in orig_patch_tree

    # Fallback без base_tree/tree: строит orig_patch по C2^..C2, также без примеси C1
    it2_legacy = {**it2, "last": {k: v for k, v in it2["last"].items() if k not in ("base_tree", "tree")}}
    ar.replay_item(2, it2_legacy, args, wt, env, out)
    orig_patch_fb = (out / "orig-02.patch").read_text()
    assert "f2.txt" in orig_patch_fb and "from pkt-2 final" in orig_patch_fb
    assert "f1.txt" not in orig_patch_fb

    # Симлинки игнорируются, неоднозначное имя -> SystemExit
    sym_slot = fx["jdir"] / "wt" / "sym-slot"
    sym_slot.symlink_to(fx["jdir"] / "wt" / "pkt-1")
    with pytest.raises(SystemExit):
        ar.resolve_journal_run(fx["jdir"], "sym-slot")
    dup = fx["jdir"] / "wt" / "pkt-1" / fx["r2_pass"].name
    dup.mkdir()
    (dup / "result.json").write_text((fx["r2_pass"] / "result.json").read_text())
    with pytest.raises(SystemExit, match="неоднозначн"):
        ar.resolve_journal_run(fx["jdir"], fx["r2_pass"].name)


def test_ab_review_parallel_wave_resolve_base_and_fallback_stat(tmp_path, monkeypatch):
    fx = make_parallel_wave_fixture(tmp_path)
    rab = load_tool_mod("tools/review_ab.py", "review_ab_test_mod")
    monkeypatch.chdir(Path.cwd())
    dl = rab.load_dl(fx["repo"])
    monkeypatch.setattr(dl, "RUNS", fx["jdir"])

    # Разрешение полного имени в RUNS/wt/pkt-2/ и короткого имени слота pkt-2
    items = rab.load_items(dl, fx["repo"], [fx["r2_pass"].name, "pkt-2"])
    assert len(items) == 2
    for it in items:
        assert it["run_dir"] == fx["r2_pass"].resolve()
        assert it["parent"] == fx["h0"]
        assert it["commit_parent"] == fx["c1"]
        assert it["commit"] == fx["c2"]

    wt = tmp_path / "wt-review"
    subprocess.run(["git", "worktree", "add", "-q", "--detach", str(wt), fx["h0"]], cwd=fx["repo"], check=True)
    out = tmp_path / "out-review"
    out.mkdir()
    captured = []

    def fake_run_opencode(dl_arg, prompt, wt_arg, model, out_arg, tag, timeout):
        captured.append({
            "prompt": prompt,
            "f1": (wt_arg / "f1.txt").read_text(),
            "f2": (wt_arg / "f2.txt").read_text(),
        })
        return "COVERAGE: full\nNONBLOCKING: none\nVERDICT: APPROVE\n", {"wall_s": 1, "cost_usd": 0, "tokens": {}}

    monkeypatch.setattr(rab, "run_opencode_review", fake_run_opencode)
    args = SimpleNamespace(model="p/m", timeout=60, no_judge=True, judge_model="p/j", judge_timeout=60)

    # Штатный путь: diff-0.patch применяется к H0 чисто (f1.txt ещё в состоянии H0, f2.txt изменён)
    rab.replay_item(dl, 1, items[0], args, wt, out)
    assert captured[-1]["f1"] == "orig1\n" and captured[-1]["f2"] == "from pkt-2 final\n"
    assert "f2.txt" in captured[-1]["prompt"] and "f1.txt" not in captured[-1]["prompt"]

    # Fallback-путь: если diff-0.patch не применился, stat берётся строго по C2^..C2 без f1.txt
    (fx["r2_pass"] / "diff-0.patch").write_text("--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-MISSING\n+x\n")
    rab.replay_item(dl, 2, items[0], args, wt, out)
    assert "f2.txt" in captured[-1]["prompt"] and "f1.txt" not in captured[-1]["prompt"]

    # Неоднозначное имя и симлинк result.json -> SystemExit
    dup = fx["jdir"] / "wt" / "pkt-1" / fx["r2_pass"].name
    dup.mkdir()
    (dup / "result.json").write_text((fx["r2_pass"] / "result.json").read_text())
    with pytest.raises(SystemExit):
        rab.load_items(dl, fx["repo"], [fx["r2_pass"].name])

    sym_dir = fx["jdir"] / "sym-res"
    sym_dir.mkdir()
    (sym_dir / "result.json").symlink_to(fx["r1"] / "result.json")
    with pytest.raises(SystemExit):
        rab.load_items(dl, fx["repo"], ["sym-res"])


def test_ab_matrix_resolve_task_parallel_wave_symlinks_and_ambiguity(tmp_path, monkeypatch):
    fx = make_parallel_wave_fixture(tmp_path)
    monkeypatch.setattr(ab, "journal_of", lambda r: fx["jdir"])

    # Полное имя первого OPEN-запуска в RUNS/wt/pkt-2/: находит цепочку --continue до C2, база H0, verify_diff0=True
    t_open = {"id": "t-open", "repo_path": fx["repo"], "run": fx["r2_open"].name, "phases": ["impl", "review"]}
    res_open = ab.resolve_task(t_open, verify_diff0=True)
    assert res_open["run_dir"] == fx["r2_open"].resolve()
    assert res_open["commit"] == fx["c2"]
    assert res_open["parent"] == fx["h0"]
    assert res_open["diff0_ok"] is True

    # Короткое имя слота pkt-2: разрешается в последний запуск RUNS/wt/pkt-2/20261226-120500-pkt-2
    t_slot = {"id": "t-slot", "repo_path": fx["repo"], "run": "pkt-2", "phases": ["impl", "review"]}
    res_slot = ab.resolve_task(t_slot, verify_diff0=True)
    assert res_slot["run_dir"] == fx["r2_pass"].resolve()
    assert res_slot["commit"] == fx["c2"]
    assert res_slot["parent"] == fx["h0"]
    assert res_slot["diff0_ok"] is True

    # Симлинк в RUNS/wt игнорируется
    (fx["jdir"] / "wt" / "sym-slot").symlink_to(fx["jdir"] / "wt" / "pkt-1")
    with pytest.raises(RuntimeError, match="запуск не найден"):
        ab.resolve_task({"id": "t-sym", "repo_path": fx["repo"], "run": "sym-slot", "phases": ["impl"]})

    # Неоднозначное имя запуска -> RuntimeError
    dup = fx["jdir"] / "wt" / "pkt-1" / fx["r2_pass"].name
    dup.mkdir()
    (dup / "result.json").write_text((fx["r2_pass"] / "result.json").read_text())
    with pytest.raises(RuntimeError, match="неоднозначн"):
        ab.resolve_task({"id": "t-dup", "repo_path": fx["repo"], "run": fx["r2_pass"].name, "phases": ["impl"]})


def test_run_review_cell_includes_review_rules(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    make_git_repo(repo)
    (repo / "REVIEW.md").write_text("# Правила ревью\nПроверяй инвариант XYZ.\n")
    subprocess.run(["git", "add", "REVIEW.md"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "add REVIEW.md"], cwd=repo, check=True)
    parent = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    (repo / "a.txt").write_text("v2\n")
    diff0 = tmp_path / "run1" / "diff-0.patch"
    diff0.parent.mkdir(parents=True)
    diff0.write_text(subprocess.check_output(["git", "diff"], cwd=repo, text=True))
    subprocess.run(["git", "checkout", "--", "a.txt"], cwd=repo, check=True)

    wt = tmp_path / "wt-rev"
    subprocess.run(["git", "worktree", "add", "-q", "--detach", str(wt), parent], cwd=repo, check=True)
    captured = {}

    def fake_run_readonly(dl_arg, spec, prompt, wt_arg, raw_path, timeout_s, tag, nudge_review=False):
        captured["prompt"] = prompt
        return "COVERAGE: full\nNONBLOCKING: none\nVERDICT: APPROVE\n", {
            "wall_s": 1.0, "tokens": ab.zero_tokens(), "cost_usd": 0.0,
        }

    monkeypatch.setattr(ab, "run_readonly_model", fake_run_readonly)
    dl = ab.load_dl()
    task = {
        "id": "t1", "repo_path": repo, "parent": parent, "stack": "Test",
        "run_dir": diff0.parent, "diff0_path": diff0, "task_text": "Обнови a.txt",
        "orig": {"args": {"scope": ["a.txt"]}, "out_of_scope": []},
    }
    cand = {"id": "c1", "model": "agy:gemini-helium-high"}
    suite = {"review": {"timeout_s": 60}}
    meta = ab.run_review_cell(dl, task, cand, suite, wt, tmp_path / "cell")
    assert meta["status"] == "OK"
    assert "Проверяй инвариант XYZ." in captured["prompt"]


def test_ab_replay_resolve_journal_run_rejects_relative_symlink_in_cwd(tmp_path, monkeypatch):
    ar = load_tool_mod("tools/ab_replay.py", "ab_replay_sym_mod")
    real_dir = tmp_path / "real-run"
    real_dir.mkdir()
    (real_dir / "result.json").write_text(json.dumps({"status": "PASS"}))
    link_dir = tmp_path / "link-parent"
    link_dir.symlink_to(tmp_path)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="симлинк"):
        ar.resolve_journal_run(tmp_path / "journal", "link-parent/real-run")


def test_ab_replay_resolve_slot_named_wt(tmp_path):
    ar = load_tool_mod("tools/ab_replay.py", "ab_replay_wt_slot_mod")
    jdir = tmp_path / "journal"
    r1 = jdir / "wt" / "wt" / "20261226-120000-wt"
    r2 = jdir / "wt" / "wt" / "20261226-120500-wt"
    for r in (r1, r2):
        r.mkdir(parents=True)
        (r / "result.json").write_text(json.dumps({"status": "PASS"}))

    assert ar.resolve_journal_run(jdir, "wt") == r2


def test_ab_matrix_validate_outside_git_repo_ignores_cwd_collision(tmp_path, monkeypatch):
    fx = make_parallel_wave_fixture(tmp_path)
    outside = tmp_path / "outside-no-git"
    outside.mkdir()
    # Одноимённые каталоги в cwd не должны перехватывать поиск в журнале repo_path
    for collide in (fx["r1"].name, "pkt-2"):
        cdir = outside / collide
        cdir.mkdir()
        (cdir / "result.json").write_text(json.dumps({"commit": "0" * 40, "head": "0" * 40}))

    manifest = outside / "suite.toml"
    manifest.write_text(f"""
name = "outside-validate"
worktree_root = "{tmp_path / 'wt'}"
[impl]
[[impl.candidates]]
id = "m1"
model = "agy:gemini-4-neon-medium"
[[tasks]]
id = "t1"
repo = "{fx['repo']}"
run = "{fx['r1'].name}"
stack = "Test"
phases = ["impl", "review"]
[[tasks]]
id = "t2"
repo = "{fx['repo']}"
run = "pkt-2"
stack = "Test"
phases = ["impl", "review"]
""")
    monkeypatch.setattr(ab, "journal_of", lambda r: fx["jdir"])
    monkeypatch.setattr(ab, "load_dl", lambda: (_ for _ in ()).throw(AssertionError("validate must not call load_dl")))
    monkeypatch.chdir(outside)

    rc = ab.main(["validate", str(manifest)])
    assert rc == 0


def test_ab_parent_fallback_and_symlink_result_in_wt_slot(tmp_path, monkeypatch):
    fx = make_parallel_wave_fixture(tmp_path)
    ar = load_tool_mod("tools/ab_replay.py", "ab_replay_fb_mod")
    monkeypatch.setattr(ab, "journal_of", lambda r: fx["jdir"])

    # Невалидный head в r1 -> fallback parent = commit_parent (h0)
    r1_data = json.loads((fx["r1"] / "result.json").read_text())
    r1_data["head"] = "deadbeef" * 5
    (fx["r1"] / "result.json").write_text(json.dumps(r1_data))

    # Отсутствующий head в r2_open -> fallback parent = commit_parent (c1)
    r2_open_data = json.loads((fx["r2_open"] / "result.json").read_text())
    r2_open_data.pop("head", None)
    (fx["r2_open"] / "result.json").write_text(json.dumps(r2_open_data))

    items = ar.load_items(fx["repo"], fx["jdir"], fx["h0"], fx["c2"])
    assert len(items) == 2
    assert items[0]["parent"] == fx["h0"] and items[0]["commit_parent"] == fx["h0"]
    assert items[1]["parent"] == fx["c1"] and items[1]["commit_parent"] == fx["c1"]

    runs = ar.load_runs(fx["repo"], fx["jdir"], [fx["r1"].name, fx["r2_open"].name])
    assert runs[0]["parent"] == fx["h0"]
    assert runs[1]["parent"] == fx["c1"]

    rt_missing_head = ab.resolve_task({"id": "t-fb", "repo_path": fx["repo"], "run": fx["r2_open"].name, "phases": ["impl"]})
    assert rt_missing_head["parent"] == fx["c1"]

    # Симлинковый result.json внутри RUNS/wt/<slot>/<run>/ должен игнорироваться
    sym_run = fx["jdir"] / "wt" / "pkt-1" / "20261226-130000-pkt-1"
    sym_run.mkdir()
    (sym_run / "result.json").symlink_to(fx["r1"] / "result.json")

    assert sym_run not in ar.iter_journal_run_dirs(fx["jdir"])
    assert ar.resolve_journal_run(fx["jdir"], "pkt-1") == fx["r1"]
    with pytest.raises(SystemExit):
        ar.resolve_journal_run(fx["jdir"], sym_run.name)

    with pytest.raises(RuntimeError, match="запуск не найден"):
        ab.resolve_task({"id": "t-sym-res", "repo_path": fx["repo"], "run": sym_run.name, "phases": ["impl"]})
    rt_slot = ab.resolve_task({"id": "t-slot-clean", "repo_path": fx["repo"], "run": "pkt-1", "phases": ["impl"]})
    assert rt_slot["run_dir"] == fx["r1"].resolve()


def test_ab_rejects_symlinked_journal_dir_for_slot_name(tmp_path):
    fx = make_parallel_wave_fixture(tmp_path)
    ar = load_tool_mod("tools/ab_replay.py", "ab_replay_sym_jdir_mod")
    sym_jdir = tmp_path / "journal-symlink"
    sym_jdir.symlink_to(fx["jdir"])

    assert ab.iter_journal_run_dirs(sym_jdir) == []
    assert ar.iter_journal_run_dirs(sym_jdir) == []

    with pytest.raises(RuntimeError, match="запуск не найден"):
        ab.resolve_journal_run_dir(sym_jdir, "pkt-1", "t-sym-j")

    with pytest.raises(SystemExit):
        ar.resolve_journal_run(sym_jdir, "pkt-1")



