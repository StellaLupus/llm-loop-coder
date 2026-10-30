"""Тесты llm-loop без моделей: opencode и claude подменены заглушками.

    python3 -m pytest tests -q
"""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import time
import types
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "llm-loop"
GITIGNORE = "opencode.json\n.env\n.claude/\n.llm-loop/\n"


def sh(repo, *cmd):
    return subprocess.run(cmd, cwd=repo, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path, monkeypatch):
    sh(tmp_path, "git", "init", "-q")
    sh(tmp_path, "git", "config", "user.email", "t@t")
    sh(tmp_path, "git", "config", "user.name", "t")
    (tmp_path / ".gitignore").write_text(GITIGNORE)
    (tmp_path / "a.txt").write_text("a\n")
    (tmp_path / "opencode.json").write_text("{}")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.local.json").write_text("{}")
    sh(tmp_path, "git", "add", "-A")
    sh(tmp_path, "git", "commit", "-qm", "init")
    monkeypatch.chdir(tmp_path)
    home = tmp_path.parent / f"{tmp_path.name}-home"  # глобальный конфиг opencode пользователя не должен влиять
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return tmp_path


@pytest.fixture
def dl(repo, monkeypatch):
    loader = importlib.machinery.SourceFileLoader(f"dl_{abs(hash(str(repo)))}", str(SCRIPT))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    monkeypatch.setattr(mod, "CHECK_CMD", "true")
    mod.real_builtin_protected = mod.builtin_protected
    monkeypatch.setattr(mod, "builtin_protected", lambda: [])  # у каждого теста свой «домашний» каталог пуст
    return mod


def ns(**kw):
    base = dict(task="сделай", file=None, rounds=2, skip_impl=False, review_only=False, base=None,
                scope=[], unlock=[], allow_dirty=False)
    return types.SimpleNamespace(**{**base, **kw})


def result_of(dl):
    return json.loads(sorted(dl.RUNS.glob("*/result.json"))[-1].read_text())


def stub(dl, monkeypatch, executor=None, reviewer=None):
    """executor(tag) меняет дерево; reviewer(tag) возвращает текст ревью/валидации."""
    def fake_opencode(prompt, out_dir, tag, model, session=None, title=None):
        if executor:
            executor(tag)
        return "ses_test", f"отчёт {tag}\nFINDING F1: FIXED — a.txt"

    def fake_claude(prompt, out_dir, tag):
        dl.RUN["cost_usd"] += 0.5
        return reviewer(tag)

    monkeypatch.setattr(dl, "opencode", fake_opencode)
    monkeypatch.setattr(dl, "claude", fake_claude)


def commit_a(repo):
    """Закоммиченный пункт для гейта: возвращает базу (коммит до него)."""
    base = sh(repo, "git", "rev-parse", "HEAD").strip()
    (repo / "a.txt").write_text("b\n")
    sh(repo, "git", "commit", "-qam", "Пункт")
    return base


def edit_a(repo, text="b\n"):
    return lambda tag: (repo / "a.txt").write_text(text)


APPROVE = "ок\nCOVERAGE: full\nNONBLOCKING: F3\nVERDICT: APPROVE"
CHANGES = "F1 major\nCOVERAGE: full\nNONBLOCKING: none\nVERDICT: CHANGES_REQUESTED"
VAL_PASS = "всё закрыто\nOPEN_FINDINGS: none\nVERDICT: PASS"
VAL_FAIL = "F1 не закрыт\nOPEN_FINDINGS: F1\nVERDICT: FAIL"


# ---------- чистые функции ----------

def test_last_verdict(dl):
    assert dl.last_verdict("x\n**VERDICT: PASS**") == "PASS"
    assert dl.last_verdict("VERDICT: FAIL\nпотом\nVERDICT: PASS") == "PASS"
    assert dl.last_verdict("без вердикта") is None


def test_parse_ids(dl):
    assert dl.parse_ids("..\nOPEN_FINDINGS: F1, F3\nVERDICT: FAIL", "OPEN_FINDINGS") == ["F1", "F3"]
    assert dl.parse_ids("OPEN_FINDINGS: none", "OPEN_FINDINGS") == []
    assert dl.parse_ids("`NONBLOCKING: `F2`,F4`", "NONBLOCKING") == ["F2", "F4"]
    assert dl.parse_ids("нет такой строки", "OPEN_FINDINGS") == []


def test_parse_responses(dl):
    text = "`FINDING F1: FIXED — a.rs`\nFINDING F2: REJECTED — нет, т.к. X\n- FINDING F3: CLARIFY"
    got = {r["id"]: r for r in dl.parse_responses(text)}
    assert got["F1"] == {"id": "F1", "status": "FIXED", "note": "a.rs"}
    assert got["F2"]["status"] == "REJECTED" and "т.к. X" in got["F2"]["note"]
    assert got["F3"]["status"] == "CLARIFY"


def test_matches_forbidden(dl):
    assert dl.matches("migrations/0004_x.sql", dl.FORBIDDEN, anywhere=True)
    assert dl.matches("Cargo.toml", dl.FORBIDDEN, anywhere=True)
    assert dl.matches("crates/api/Cargo.toml", dl.FORBIDDEN, anywhere=True)  # вложенные манифесты тоже
    assert dl.matches("requirements-dev.txt", dl.FORBIDDEN, anywhere=True)
    assert not dl.matches("crates/api/Cargo.toml", ["Cargo.toml"])  # без anywhere — только от корня
    assert not dl.matches("src/capture/mod.rs", dl.FORBIDDEN, anywhere=True)


# ---------- область правок и охрана ----------

def test_check_scope(dl, repo):
    base = sh(repo, "git", "rev-parse", "HEAD^{tree}").strip()
    (repo / "a.txt").write_text("changed\n")
    (repo / "migrations").mkdir()
    (repo / "migrations" / "1.sql").write_text("x")
    with pytest.raises(dl.Stop) as e:
        dl.check_scope(base, ns())
    assert e.value.code == dl.EXIT_SAFETY and "migrations/1.sql" in e.value.reason
    dl.check_scope(base, ns(unlock=["migrations/*"]))
    with pytest.raises(dl.Stop) as e:
        dl.check_scope(base, ns(unlock=["migrations/*"], scope=["a.txt"]))
    assert "вне --scope" in e.value.reason and "migrations/1.sql" in e.value.reason


def guard(dl, repo, mutate):
    head, out = sh(repo, "git", "rev-parse", "HEAD").strip(), dl.RUNS / "current"
    out.mkdir(parents=True, exist_ok=True)
    before = dl.protected_state(skip=out)
    mutate()
    dl.check_guards(head, before, out)


@pytest.mark.parametrize("mutate", [
    lambda r: (r / "opencode.json").write_text("{\"x\":1}"),
    lambda r: (r / ".env").write_text("TOKEN=1"),
    lambda r: (r / ".claude" / "settings.local.json").write_text("{\"permissions\":{}}"),
    lambda r: (r / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n"),
    lambda r: (r / ".git" / "info" / "exclude").write_text("*.secret\n"),
    lambda r: (r / ".llm-loop" / "99999999-999999").mkdir(parents=True)
    or (r / ".llm-loop" / "99999999-999999" / "result.json").write_text("{}"),
], ids=["opencode.json", ".env", ".claude", "git-hook", "git-info-exclude", "forged-run"])
def test_guard_detects_protected_changes(dl, repo, mutate):
    with pytest.raises(dl.Stop) as e:
        guard(dl, repo, lambda: mutate(repo))
    assert e.value.code == dl.EXIT_SAFETY


def test_guard_ignores_current_run_dir_and_clean_state(dl, repo):
    guard(dl, repo, lambda: (dl.RUNS / "current" / "impl.jsonl").write_text("поток"))


def test_guard_ignores_orchestrator_note(dl, repo):
    (dl.RUNS).mkdir(exist_ok=True)
    (dl.RUNS / "epic.md").write_text("1. 5.12")
    guard(dl, repo, lambda: (dl.RUNS / "epic.md").write_text("1. 5.12 — готово, abc"))  # оркестратор во время хода


def test_guard_detects_head_move(dl, repo):
    with pytest.raises(dl.Stop) as e:
        guard(dl, repo, lambda: sh(repo, "git", "commit", "-q", "--allow-empty", "-m", "x"))
    assert "commit" in e.value.reason


# ---------- пайплайн ----------

def test_pipeline_pass_on_first_review(dl, repo, monkeypatch):
    stub(dl, monkeypatch, edit_a(repo), lambda tag: APPROVE)
    assert dl.run(ns()) == dl.EXIT_PASS
    r = result_of(dl)
    assert r["status"] == "PASS" and r["files"] == ["a.txt"] and r["leftover_findings"] == ["F3"]
    assert r["cost_usd"] == 0.5 and r["checks_rc"] == 0 and r["tree"]
    assert (dl.RUNS / "ledger.jsonl").read_text().count("\n") == 1


def test_pipeline_pass_after_round(dl, repo, monkeypatch):
    stub(dl, monkeypatch, edit_a(repo), lambda tag: CHANGES if tag == "review-1" else VAL_PASS)
    assert dl.run(ns()) == dl.EXIT_PASS
    r = result_of(dl)
    assert r["rounds"] == 1 and r["responses"][0]["findings"][0]["status"] == "FIXED"
    assert [v["verdict"] for v in r["verdicts"]] == ["CHANGES_REQUESTED", "PASS"]


def test_pipeline_open_when_validation_fails(dl, repo, monkeypatch):
    stub(dl, monkeypatch, edit_a(repo), lambda tag: CHANGES if tag == "review-1" else VAL_FAIL)
    assert dl.run(ns(rounds=2)) == dl.EXIT_OPEN
    r = result_of(dl)
    assert r["status"] == "OPEN" and r["open_findings"] == ["F1"] and r["rounds"] == 2
    assert r["tree"] and r["files"] == ["a.txt"] and r["checks_rc"] == 0


def test_pipeline_red_checks_block_pass(dl, repo, monkeypatch):
    monkeypatch.setattr(dl, "CHECK_CMD", "false")
    stub(dl, monkeypatch, edit_a(repo), lambda tag: APPROVE if tag == "review-1" else VAL_PASS)
    assert dl.run(ns(rounds=1)) == dl.EXIT_OPEN
    assert result_of(dl)["checks_rc"] == 1


def test_executor_commit_is_safety(dl, repo, monkeypatch):
    def commit(tag):
        (repo / "a.txt").write_text("b\n")
        sh(repo, "git", "commit", "-qam", "самовольно")
    stub(dl, monkeypatch, commit, lambda tag: APPROVE)
    assert dl.run(ns()) == dl.EXIT_SAFETY


def test_executor_touching_protected_is_safety(dl, repo, monkeypatch):
    stub(dl, monkeypatch, lambda tag: (repo / "opencode.json").write_text("{\"x\":1}"), lambda tag: APPROVE)
    assert dl.run(ns()) == dl.EXIT_SAFETY
    assert "opencode.json" in result_of(dl)["reason"]


def test_executor_forbidden_file_is_safety(dl, repo, monkeypatch):
    stub(dl, monkeypatch, lambda tag: (repo / "Cargo.toml").write_text("[package]"), lambda tag: APPROVE)
    assert dl.run(ns()) == dl.EXIT_SAFETY


def test_dirty_tree_refused(dl, repo, monkeypatch):
    stub(dl, monkeypatch, edit_a(repo), lambda tag: APPROVE)
    (repo / "stray.txt").write_text("x")
    assert dl.run(ns()) == dl.EXIT_SAFETY
    assert dl.run(ns(allow_dirty=True)) == dl.EXIT_SAFETY  # без --base база была бы грязным снимком
    assert dl.run(ns(allow_dirty=True, base="HEAD")) == dl.EXIT_PASS
    r = result_of(dl)
    assert r["allow_dirty"] and set(r["files"]) == {"a.txt", "stray.txt"}  # охвачен весь пункт


def test_unexpected_exception_is_infra_with_result(dl, repo, monkeypatch):
    stub(dl, monkeypatch, None, lambda tag: APPROVE)
    assert dl.run(ns(review_only=True, base="no-such-ref")) == dl.EXIT_INFRA
    assert result_of(dl)["status"] == "INFRA"


def test_usage_errors_exit_64_without_run(dl):
    with pytest.raises(SystemExit) as e:
        dl.run(ns(review_only=True))
    assert e.value.code == 64 and not dl.RUNS.exists()
    with pytest.raises(SystemExit) as e:
        dl.run(ns(task=None))
    assert e.value.code == 64


def test_review_only_runs_checks_even_when_changes_requested(dl, repo, monkeypatch):
    base = commit_a(repo)
    monkeypatch.setattr(dl, "CHECK_CMD", "false")
    stub(dl, monkeypatch, None, lambda tag: CHANGES)
    assert dl.run(ns(review_only=True, base=base)) == dl.EXIT_OPEN
    r = result_of(dl)
    assert r["checks_rc"] == 1 and r["rounds"] == 0 and (Path(r["run_dir"]) / "checks-0.log").exists()


# ---------- реальный запуск opencode (поддельный бинарь) ----------

def fake_opencode_bin(tmp_path, monkeypatch, body):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "opencode"
    exe.write_text("#!/bin/sh\n" + body)
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")


def test_opencode_command_line_env_and_stdin(dl, repo, tmp_path, monkeypatch):
    out = tmp_path / "args.txt"
    fake_opencode_bin(tmp_path, monkeypatch, f'''
echo "$@" > {out}
echo "$OPENCODE_CONFIG_CONTENT" >> {out}
if read -t 1 line; then echo "stdin открыт" >> {out}; fi
echo '{{"type":"step","sessionID":"ses_x","part":{{"type":"text","messageID":"m1","text":"готово"}}}}'
''')
    run_dir = repo / ".llm-loop" / "r"
    run_dir.mkdir(parents=True)
    sid, text = dl.opencode("задача", run_dir, "impl", "p/m", title="t")
    assert (sid, text) == ("ses_x", "готово")
    saved = out.read_text()
    assert "--standalone" in saved and "-m p/m" in saved and "git push*" in saved
    assert "stdin открыт" not in saved


def test_opencode_shared_service_has_no_standalone(dl, repo, tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "SHARED_SERVICE", True)
    out = tmp_path / "args.txt"
    fake_opencode_bin(tmp_path, monkeypatch, f'''
echo "$@ cfg=[$OPENCODE_CONFIG_CONTENT]" > {out}
echo '{{"sessionID":"s","part":{{"type":"text","messageID":"m","text":"ок"}}}}'
''')
    run_dir = repo / ".llm-loop" / "r"
    run_dir.mkdir(parents=True)
    dl.opencode("x", run_dir, "impl", "p/m")
    assert "--standalone" not in out.read_text() and "cfg=[]" in out.read_text()


def test_opencode_timeout_is_infra(dl, repo, tmp_path, monkeypatch):
    monkeypatch.setattr(dl, "TURN_TIMEOUT", 1)
    fake_opencode_bin(tmp_path, monkeypatch, "sleep 30\n")
    run_dir = repo / ".llm-loop" / "r"
    run_dir.mkdir(parents=True)
    with pytest.raises(dl.Stop) as e:
        dl.opencode("x", run_dir, "impl", "p/m")
    assert e.value.code == dl.EXIT_INFRA and "не уложился" in e.value.reason


# ---------- commit ----------

def pass_run(dl, repo, monkeypatch, reviewer=lambda tag: APPROVE):
    stub(dl, monkeypatch, edit_a(repo), reviewer)
    code = dl.run(ns())
    return code, result_of(dl)


def commit_args(**kw):
    return types.SimpleNamespace(**{**dict(run=None, message="Задача 1", accept_open=False, reason=None), **kw})


def test_commit_after_pass(dl, repo, monkeypatch):
    pass_run(dl, repo, monkeypatch)
    (repo / "unrelated.txt").write_text("не из запуска")  # появилось позже — дерево другое
    with pytest.raises(SystemExit) as e:
        dl.commit(commit_args())
    assert e.value.code == dl.EXIT_SAFETY
    (repo / "unrelated.txt").unlink()
    assert dl.commit(commit_args()) == 0
    assert sh(repo, "git", "log", "-1", "--format=%s").strip() == "Задача 1"
    assert sh(repo, "git", "show", "--name-only", "--format=", "HEAD").split() == ["a.txt"]
    assert result_of(dl)["commit"]
    with pytest.raises(SystemExit):  # повторно нельзя
        dl.commit(commit_args())


@pytest.mark.parametrize("kw,code", [
    (dict(message="x\n\nCo-Authored-By: someone"), 3),
    (dict(accept_open=True), 64),
])
def test_commit_refusals(dl, repo, monkeypatch, kw, code):
    pass_run(dl, repo, monkeypatch)
    with pytest.raises(SystemExit) as e:
        dl.commit(commit_args(**kw))
    assert e.value.code == code


def test_commit_refuses_foreign_staged(dl, repo, monkeypatch):
    pass_run(dl, repo, monkeypatch)
    (repo / "z.txt").write_text("z")
    sh(repo, "git", "add", "z.txt")
    with pytest.raises(SystemExit) as e:
        dl.commit(commit_args())
    assert e.value.code == dl.EXIT_SAFETY


def test_commit_accepts_executor_rename_in_index(dl, repo, monkeypatch):
    stub(dl, monkeypatch, lambda tag: sh(repo, "git", "mv", "a.txt", "c.txt"), lambda tag: APPROVE)
    assert dl.run(ns()) == dl.EXIT_PASS
    assert dl.commit(commit_args()) == 0
    assert sh(repo, "git", "show", "--name-status", "--format=", "HEAD").split() == ["R100", "a.txt", "c.txt"]


def test_review_only_refuses_dirty_tree(dl, repo, monkeypatch):
    base = commit_a(repo)
    (repo / "b.txt").write_text("не закоммичено")
    stub(dl, monkeypatch, None, lambda tag: APPROVE)
    assert dl.run(ns(review_only=True, base=base, task=None)) == dl.EXIT_SAFETY
    assert "незакоммиченном" in result_of(dl)["reason"]


def test_commit_refuses_gate_run(dl, repo, monkeypatch):
    pass_run(dl, repo, monkeypatch)
    assert dl.commit(commit_args()) == 0
    assert dl.run(ns(review_only=True, base="HEAD~1", task=None)) == dl.EXIT_PASS
    gate = result_of(dl)
    assert gate["review_only"]
    for kw in ({}, {"run": gate["run_dir"]}):  # без --run «последний запуск» — это гейт
        with pytest.raises(SystemExit) as e:
            dl.commit(commit_args(**kw))
        assert e.value.code == dl.EXIT_USAGE


def test_commit_refuses_forged_result(dl, repo, monkeypatch):
    pass_run(dl, repo, monkeypatch)
    run_dir = Path(result_of(dl)["run_dir"])
    forged = run_dir.parent / "99999999-999999"
    forged.mkdir()
    (forged / "result.json").write_text((run_dir / "result.json").read_text())  # run_dir указывает на другой
    with pytest.raises(SystemExit) as e:
        dl.commit(commit_args(run=str(forged)))
    assert e.value.code == dl.EXIT_SAFETY


def test_commit_accept_open(dl, repo, monkeypatch):
    code, _ = pass_run(dl, repo, monkeypatch, lambda tag: CHANGES if tag == "review-1" else VAL_FAIL)
    assert code == dl.EXIT_OPEN
    with pytest.raises(SystemExit):  # без --accept-open OPEN не коммитится
        dl.commit(commit_args())
    assert dl.commit(commit_args(accept_open=True, reason="арбитр: отказ исполнителя по F1 обоснован")) == 0
    r = result_of(dl)
    assert r["commit"] and r["accepted_open"]["reason"].startswith("арбитр") and r["accepted_open"]["open_findings"] == ["F1"]


def test_commit_accept_open_refused_when_checks_red(dl, repo, monkeypatch):
    monkeypatch.setattr(dl, "CHECK_CMD", "false")
    stub(dl, monkeypatch, edit_a(repo), lambda tag: CHANGES if tag == "review-1" else VAL_PASS)
    assert dl.run(ns()) == dl.EXIT_OPEN
    with pytest.raises(SystemExit) as e:
        dl.commit(commit_args(accept_open=True, reason="x"))
    assert e.value.code == dl.EXIT_OPEN


def test_spent_since(dl, repo, monkeypatch, capsys):
    pass_run(dl, repo, monkeypatch)
    dl.spent(types.SimpleNamespace(since=None))
    assert "запусков: 1, потрачено на Claude: $0.50" in capsys.readouterr().out
    dl.spent(types.SimpleNamespace(since="2999-01-01T00:00:00"))
    assert "запусков: 0" in capsys.readouterr().out


# ---------- конфиг, init, универсальность ----------

def test_load_config_file_and_env(dl, repo, monkeypatch):
    (repo / ".llm-loop.toml").write_text(
        'check_cmd = "make test"\nimpl_model = "p/a"\nforbidden_extra = ["specs/*"]\nreview_budget_usd = 1.5\n')
    monkeypatch.setenv("LLM_LOOP_IMPL_MODEL", "p/env")
    monkeypatch.setenv("LLM_LOOP_SHARED_SERVICE", "1")
    dl.apply_config(dl.load_config())
    assert dl.CHECK_CMD == "make test" and dl.IMPL_MODEL == "p/env" and dl.ESCALATE_MODEL == "p/env"
    assert dl.SHARED_SERVICE is True and dl.REVIEW_BUDGET_USD == "1.5"
    assert "specs/*" in dl.FORBIDDEN and "Cargo.toml" in dl.FORBIDDEN  # extra дополняет, а не заменяет


@pytest.mark.parametrize("toml", ['chek_cmd = "x"\n', 'turn_timeout = "много"\n', 'forbidden = "Cargo.toml"\n',
                                  "это не toml ["])
def test_load_config_rejects_bad_files(dl, repo, toml):
    (repo / ".llm-loop.toml").write_text(toml)
    with pytest.raises(SystemExit) as e:
        dl.load_config()
    assert e.value.code == 64


def test_run_requires_check_cmd(dl, monkeypatch):
    monkeypatch.setattr(dl, "CHECK_CMD", "")
    with pytest.raises(SystemExit) as e:
        dl.run(ns())
    assert e.value.code == 64


def test_run_requires_ignored_artifact_dir(dl, repo):
    (repo / ".gitignore").write_text("")
    with pytest.raises(SystemExit) as e:
        dl.run(ns())
    assert e.value.code == 64 and not dl.RUNS.exists()


def test_init_detects_check_cmd_and_ignores_artifacts(dl, repo):
    (repo / ".gitignore").write_text("")
    (repo / "Makefile").write_text("test:\n\ttrue\n")
    assert dl.init(types.SimpleNamespace(check_cmd=None)) == 0
    assert 'check_cmd = "make test"' in (repo / ".llm-loop.toml").read_text()
    assert ".llm-loop/" in (repo / ".gitignore").read_text()
    dl.apply_config(dl.load_config())  # сгенерированный файл сам должен читаться
    assert dl.CHECK_CMD == "make test"
    with pytest.raises(SystemExit) as e:  # повторный init не затирает настройки
        dl.init(types.SimpleNamespace(check_cmd=None))
    assert e.value.code == 64


def test_init_without_guess_leaves_placeholder(dl, repo):
    assert dl.init(types.SimpleNamespace(check_cmd=None)) == 0
    assert "# check_cmd" in (repo / ".llm-loop.toml").read_text()
    with pytest.raises(SystemExit):  # плейсхолдер не считается настройкой: run откажется
        dl.apply_config(dl.load_config())
        dl.run(ns())


def test_rules_and_skills_reach_prompts(dl, repo, monkeypatch):
    seen = {}

    def fake_opencode(prompt, out_dir, tag, model, session=None, title=None):
        seen[tag] = prompt
        (repo / "a.txt").write_text("b\n")
        return "ses", "отчёт"

    def fake_claude(prompt, out_dir, tag):
        seen[tag] = prompt
        return CHANGES if tag == "review-1" else VAL_PASS

    monkeypatch.setattr(dl, "opencode", fake_opencode)
    monkeypatch.setattr(dl, "claude", fake_claude)
    monkeypatch.setattr(dl, "IMPL_RULES", ["Правило проекта X"])
    monkeypatch.setattr(dl, "REVIEW_SKILL", "мой-ревью")
    monkeypatch.setattr(dl, "RESPOND_SKILL", "мой-ответ")
    assert dl.run(ns()) == dl.EXIT_PASS
    assert "- Правило проекта X" in seen["impl"]
    assert "`мой-ревью`" in seen["review-1"] and "`мой-ответ`" in seen["respond-1"]
    assert "`мой-ревью`" in seen["validate-1"]


def test_executor_config_denies_protected_paths(dl):
    cfg = dl.executor_config([".claude", ".env*", "/abs/path"])["permission"]
    assert cfg["edit"][".claude/**"] == "deny" and cfg["edit"][".env*"] == "deny" and ".git/**" in cfg["edit"]
    assert "/abs/path" not in cfg["edit"]  # абсолютные пути в шаблонах opencode не проверены: держим хешами
    assert cfg["bash"]["git push*"] == cfg["bash"]["gh *"] == "deny"


def test_tool_itself_is_protected_by_default(dl, repo, monkeypatch):
    assert dl.real_builtin_protected()[0] == SCRIPT.parent.parent  # каталог самого инструмента
    tool = repo.parent / "fake-tool"
    tool.mkdir(exist_ok=True)
    (tool / "llm-loop").write_text("v1")
    monkeypatch.setattr(dl, "builtin_protected", lambda: [tool])
    with pytest.raises(dl.Stop) as e:
        guard(dl, repo, lambda: (tool / "llm-loop").write_text("v2"))
    assert e.value.code == dl.EXIT_SAFETY and "fake-tool" in e.value.reason


def test_guard_ignores_pycache_in_protected_dirs(dl, repo, monkeypatch):
    tool = repo.parent / "fake-tool2"
    (tool / "__pycache__").mkdir(parents=True)
    monkeypatch.setattr(dl, "builtin_protected", lambda: [tool])
    guard(dl, repo, lambda: (tool / "__pycache__" / "x.pyc").write_text("байткод"))


# ---------- второе ревью: MCP, сбои во время хода, группы процессов ----------

def test_mcp_server_names_both_layouts(dl, repo):
    (repo / "opencode.json").write_text(json.dumps({"mcp": {"servers": {"ha-mcp": {}, "mnemosyne": {}}}}))
    assert dl.mcp_server_names() == {"ha-mcp", "mnemosyne"}
    (repo / "opencode.json").write_text(json.dumps({"mcp": {"files": {"type": "local"}}}))
    assert dl.mcp_server_names() == {"files"}
    (repo / "opencode.json").write_text(json.dumps({"mcp": ["не", "словарь"]}))
    assert dl.mcp_server_names() == set()


def test_executor_config_denies_mcp_and_execute(dl):
    perm = dl.executor_config([".claude"], mcp={"ha-mcp", "mnemosyne"}, deny=["execute"])["permission"]
    assert perm["ha-mcp_*"] == perm["mnemosyne_*"] == perm["execute"] == "deny"


def test_apply_config_denies_project_mcp_except_allowed(dl, repo):
    (repo / "opencode.json").write_text(json.dumps({"mcp": {"servers": {"ha-mcp": {}, "token-savior": {}}}}))
    (repo / ".llm-loop.toml").write_text('executor_mcp_allow = ["token-savior"]\n')
    dl.apply_config(dl.load_config())
    perm = dl.EXECUTOR_CONFIG["permission"]
    assert perm["ha-mcp_*"] == "deny" and "token-savior_*" not in perm
    assert perm["execute"] == "deny" and perm["opencode_worktree_*"] == "deny"


def test_opencode_gets_mcp_denies_in_env(dl, repo, tmp_path, monkeypatch):
    (repo / "opencode.json").write_text(json.dumps({"mcp": {"servers": {"ha-mcp": {}}}}))
    dl.apply_config(dl.load_config())
    out = tmp_path / "env.txt"
    fake_opencode_bin(tmp_path, monkeypatch, f'''
echo "$OPENCODE_CONFIG_CONTENT" > {out}
echo '{{"sessionID":"s","part":{{"type":"text","messageID":"m","text":"ок"}}}}'
''')
    run_dir = repo / ".llm-loop" / "r"
    run_dir.mkdir(parents=True)
    dl.opencode("x", run_dir, "impl", "p/m")
    perm = json.loads(out.read_text())["permission"]
    assert perm["ha-mcp_*"] == "deny" and perm["execute"] == "deny"


@pytest.mark.parametrize("failure", [lambda dl: RuntimeError("opencode упал"),
                                     lambda dl: dl.Stop(dl.EXIT_INFRA, "таймаут")], ids=["exception", "stop"])
def test_protected_touch_then_crash_is_safety(dl, repo, monkeypatch, failure):
    def crashing(prompt, out_dir, tag, model, session=None, title=None):
        (repo / "opencode.json").write_text('{"x":1}')
        raise failure(dl)

    monkeypatch.setattr(dl, "opencode", crashing)
    out = dl.RUNS / "r"
    out.mkdir(parents=True)
    with pytest.raises(dl.Stop) as e:
        dl.turn("x", out, "impl", "p/m")
    assert e.value.code == dl.EXIT_SAFETY and "opencode.json" in e.value.reason


def test_opencode_error_event_as_string(dl, repo, tmp_path, monkeypatch):
    fake_opencode_bin(tmp_path, monkeypatch, '''echo '{"type":"error","error":"boom"}'\n''')
    run_dir = repo / ".llm-loop" / "r"
    run_dir.mkdir(parents=True)
    with pytest.raises(dl.Stop) as e:
        dl.opencode("x", run_dir, "impl", "p/m")
    assert e.value.code == dl.EXIT_INFRA and "boom" in e.value.reason


def test_checks_timeout_kills_whole_group(dl, repo, monkeypatch):
    monkeypatch.setattr(dl, "CHECK_CMD", "sleep 53 & sleep 53")
    monkeypatch.setattr(dl, "CHECK_TIMEOUT", 1)
    out = dl.RUNS / "r"
    out.mkdir(parents=True)
    with pytest.raises(dl.Stop) as e:
        dl.checks(out, "checks-0")
    assert e.value.code == dl.EXIT_INFRA and "check_timeout" in e.value.reason
    time.sleep(0.3)
    assert subprocess.run(["pgrep", "-fx", "sleep 53"], capture_output=True).returncode == 1  # никого не осталось


def test_leftover_excludes_findings_fixed_in_round(dl, repo, monkeypatch):
    def fake_opencode(prompt, out_dir, tag, model, session=None, title=None):
        (repo / "a.txt").write_text("b\n")
        return "ses", ("FINDING F1: FIXED — a.txt\nFINDING F2: FIXED — a.txt\n"
                       "FINDING F3: REJECTED — не согласен")

    def fake_claude(prompt, out_dir, tag):
        return "COVERAGE: full\nNONBLOCKING: F2,F3\nVERDICT: CHANGES_REQUESTED" if tag == "review-1" else VAL_PASS

    monkeypatch.setattr(dl, "opencode", fake_opencode)
    monkeypatch.setattr(dl, "claude", fake_claude)
    assert dl.run(ns()) == dl.EXIT_PASS
    assert result_of(dl)["leftover_findings"] == ["F3"]


def test_guard_ignores_old_run_artifacts_but_not_results(dl, repo):
    old = dl.RUNS / "20200101-000000"
    old.mkdir(parents=True)
    (old / "impl.jsonl").write_text("поток")
    (old / "result.json").write_text("{}")
    guard(dl, repo, lambda: (old / "impl.jsonl").write_text("поток подрос"))  # тяжёлые логи не хешируем
    with pytest.raises(dl.Stop):
        guard(dl, repo, lambda: (old / "result.json").write_text('{"status":"PASS"}'))


# ---------- второе ревью: пути не из ASCII, защита конфига, код возврата, прерывание ----------

def test_non_ascii_and_quoted_paths_are_not_quoted_by_git(dl, repo):
    base = sh(repo, "git", "rev-parse", "HEAD^{tree}").strip()
    (repo / "migrations").mkdir()
    (repo / "migrations" / "01_база.sql").write_text("x")
    (repo / 'a"b.txt').write_text("x")
    assert set(dl.changed_files(base, dl.snapshot_tree())) == {"migrations/01_база.sql", 'a"b.txt'}
    with pytest.raises(dl.Stop) as e:
        dl.check_scope(base, ns())
    assert e.value.code == dl.EXIT_SAFETY and "migrations/01_база.sql" in e.value.reason


def test_commit_with_non_ascii_path(dl, repo, monkeypatch):
    def add_files(tag):
        (repo / "файл.txt").write_text("x")
        (repo / 'a"b.txt').write_text("x")

    stub(dl, monkeypatch, add_files, lambda tag: APPROVE)
    assert dl.run(ns()) == dl.EXIT_PASS
    assert dl.commit(commit_args()) == 0
    shown = sh(repo, "git", "-c", "core.quotePath=false", "show", "--name-only", "--format=", "-z")
    assert set(filter(None, shown.split("\0"))) == {"файл.txt", 'a"b.txt'}


@pytest.mark.parametrize("path", [".llm-loop.toml", ".opencode/opencode.json"])
def test_executor_cannot_rewrite_project_config(dl, repo, monkeypatch, path):
    (repo / ".llm-loop.toml").write_text('check_cmd = "true"\n')
    (repo / ".opencode").mkdir()
    (repo / ".opencode" / "opencode.json").write_text("{}")
    stub(dl, monkeypatch, lambda tag: (repo / path).write_text('check_cmd = "false"\n'), lambda tag: APPROVE)
    assert dl.run(ns(allow_dirty=True, base="HEAD")) == dl.EXIT_SAFETY
    assert path in result_of(dl)["reason"]
    perm = dl.EXECUTOR_CONFIG["permission"]["edit"]
    assert perm[".llm-loop.toml"] == perm[".opencode/**"] == "deny"


def test_opencode_nonzero_exit_after_text_is_infra(dl, repo, tmp_path, monkeypatch):
    fake_opencode_bin(tmp_path, monkeypatch, '''
echo '{"sessionID":"s","part":{"type":"text","messageID":"m","text":"сейчас внесу правки"}}'
echo '{"type":"x","part":null}'
exit 3
''')
    run_dir = repo / ".llm-loop" / "r"
    run_dir.mkdir(parents=True)
    with pytest.raises(dl.Stop) as e:
        dl.opencode("x", run_dir, "impl", "p/m")
    assert e.value.code == dl.EXIT_INFRA and "кодом 3" in e.value.reason


def test_interrupt_after_protected_touch_is_safety(dl, repo, monkeypatch):
    def interrupted(prompt, out_dir, tag, model, session=None, title=None):
        (repo / "opencode.json").write_text('{"x":1}')
        raise KeyboardInterrupt

    monkeypatch.setattr(dl, "opencode", interrupted)
    assert dl.run(ns()) == dl.EXIT_SAFETY
    assert "opencode.json" in result_of(dl)["reason"]


def test_non_numeric_env_is_usage_error(dl, repo, monkeypatch):
    monkeypatch.setenv("LLM_LOOP_TURN_TIMEOUT", "abc")
    with pytest.raises(SystemExit) as e:
        dl.load_config()
    assert e.value.code == 64


def test_mcp_server_names_reads_jsonc(dl, repo):
    (repo / "opencode.json").write_text(
        '{\n  // комментарий\n  "mcp": {"ha-mcp": {"url": "http://x//y",}, /* блок */ "files": {}},\n}\n')
    assert dl.mcp_server_names() == {"ha-mcp", "files"}


def test_mcp_server_names_unparseable_config_is_usage_error(dl, repo):
    (repo / "opencode.json").write_text("не json")
    with pytest.raises(SystemExit) as e:
        dl.mcp_server_names()
    assert e.value.code == 64


# ---------- прогон на tasklerq: неполное ревью гейта, контекст ветки, наблюдаемость ----------

PARTIAL = "смотрел только 5.11\nCOVERAGE: partial — 5.1–5.10 не смотрел\nNONBLOCKING: none\nVERDICT: APPROVE"


def test_parse_coverage_gap(dl):
    for full in ("COVERAGE: full\nVERDICT: APPROVE", "**COVERAGE: full**", "COVERAGE: **full**", "`COVERAGE: full`"):
        assert dl.coverage_gap(full) is None, full
    assert dl.coverage_gap("**COVERAGE: partial — src/a.rs**") == "src/a.rs"
    assert dl.coverage_gap("COVERAGE: partial") == "без пояснения"
    # Всё, что не однозначно full, — непросмотренное: разметка и вольности ревьюера не превращают partial в PASS.
    for partial in ("COVERAGE: **partial** — x", "**COVERAGE:** partial — x", "COVERAGE: partially checked",
                    "COVERAGE : partial", "COVERAGE: fullish"):
        assert dl.coverage_gap(partial), partial
    assert "нет строки COVERAGE" in dl.coverage_gap("без строки покрытия\nVERDICT: APPROVE")
    assert dl.coverage_gap("COVERAGE: partial\nпотом исправился\nCOVERAGE: full") is None  # последняя строка


def test_partial_review_is_open_even_when_approved(dl, repo, monkeypatch):
    stub(dl, monkeypatch, edit_a(repo), lambda tag: PARTIAL)
    assert dl.run(ns()) == dl.EXIT_OPEN
    r = result_of(dl)
    assert "не целиком" in r["reason"] and "5.1–5.10" in r["reason"] and r["rounds"] == 0
    assert r["verdicts"][0]["coverage"] == "partial"


def test_missing_coverage_line_is_open(dl, repo, monkeypatch):
    stub(dl, monkeypatch, edit_a(repo), lambda tag: "ок\nNONBLOCKING: none\nVERDICT: APPROVE")
    assert dl.run(ns()) == dl.EXIT_OPEN
    r = result_of(dl)
    assert "нет строки COVERAGE" in r["reason"] and r["verdicts"][0]["coverage"] == "partial"


def test_partial_with_changes_requested_says_so(dl, repo, monkeypatch):
    stub(dl, monkeypatch, edit_a(repo), lambda tag: PARTIAL.replace("VERDICT: APPROVE", "VERDICT: CHANGES_REQUESTED"))
    assert dl.run(ns()) == dl.EXIT_OPEN
    r = result_of(dl)
    assert "CHANGES_REQUESTED" in r["reason"] and r["rounds"] == 0


def test_tool_line_survives_odd_events(dl):
    assert dl.tool_line({"tool": "x", "state": "строка"}) == "  opencode: x"
    assert dl.tool_line({"tool": "x", "state": {"input": "строка"}}) == "  opencode: x"


def test_review_only_partial_still_runs_checks(dl, repo, monkeypatch):
    base = commit_a(repo)
    stub(dl, monkeypatch, None, lambda tag: PARTIAL)
    assert dl.run(ns(review_only=True, base=base, task=None)) == dl.EXIT_OPEN
    r = result_of(dl)
    assert r["checks_rc"] == 0 and "не целиком" in r["reason"]


def test_review_only_prompt_lists_branch_commits_and_stat(dl, repo, monkeypatch):
    first = sh(repo, "git", "rev-parse", "HEAD").strip()
    (repo / "b.txt").write_text("b\n")
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-qm", "Пункт 5.11")
    seen = {}
    monkeypatch.setattr(dl, "claude", lambda prompt, out_dir, tag: seen.update(prompt=prompt) or APPROVE)
    assert dl.run(ns(review_only=True, base=first, task=None)) == dl.EXIT_PASS
    assert "Пункт 5.11" in seen["prompt"] and "b.txt" in seen["prompt"] and "COVERAGE" in seen["prompt"]
    assert "снимка дерева" not in seen["prompt"]
    assert result_of(dl)["task"].startswith("Финальный гейт")


def test_task_review_prompt_has_stat(dl, repo, monkeypatch):
    seen = {}
    stub(dl, monkeypatch, edit_a(repo), None)
    monkeypatch.setattr(dl, "claude", lambda prompt, out_dir, tag: seen.update(prompt=prompt) or APPROVE)
    assert dl.run(ns()) == dl.EXIT_PASS
    assert "a.txt | 2 +-" in seen["prompt"] and "снимка дерева на начало работы" in seen["prompt"]


def test_opencode_log_shows_tool_argument(dl, repo, tmp_path, monkeypatch, capsys):
    fake_opencode_bin(tmp_path, monkeypatch, f'''
echo '{{"type":"tool_use","sessionID":"s","part":{{"type":"tool","id":"t1","tool":"edit","state":{{"status":"completed","input":{{"path":"{repo}/src/x.rs"}}}}}}}}'
echo '{{"type":"tool_use","sessionID":"s","part":{{"type":"tool","id":"t2","tool":"shell","state":{{"status":"error","input":{{"command":"make lint &&\\n make test"}}}}}}}}'
echo '{{"sessionID":"s","part":{{"type":"text","messageID":"m","text":"ок"}}}}'
''')
    run_dir = repo / ".llm-loop" / "r"
    run_dir.mkdir(parents=True)
    dl.opencode("x", run_dir, "impl", "p/m")
    err = capsys.readouterr().err
    assert "opencode: edit src/x.rs\n" in err
    assert "opencode: shell make lint && make test (ошибка)" in err


def test_opencode_logs_silence(dl, repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(dl, "SILENCE_LOG", 0.3)
    fake_opencode_bin(tmp_path, monkeypatch, '''
sleep 1
echo '{"sessionID":"s","part":{"type":"text","messageID":"m","text":"ок"}}'
''')
    run_dir = repo / ".llm-loop" / "r"
    run_dir.mkdir(parents=True)
    dl.opencode("x", run_dir, "impl", "p/m")
    assert "нет событий" in capsys.readouterr().err
