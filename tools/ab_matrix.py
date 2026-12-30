#!/usr/bin/env python3
"""Мультипроектная A/B-матрица для моделей исполнителя (impl) и ревьюера (review) llm-loop.

Разделена на независимые фазы, чтобы сначала собрать все данные (без расхода квоты судьи),
а слепого судью запустить один раз поверх всех собранных артефактов (1 N-way вызов на задачу
вместо C(N,2) парных вызовов):

    tools/ab_matrix.py validate suite.toml                       # проверить манифест, коммиты и diff-0.patch
    tools/ab_matrix.py run      suite.toml --out <dir>           # собрать прогоны (--phase impl|review|all)
    tools/ab_matrix.py judge    suite.toml --out <dir> --dry-run # оценить объём промптов судьи
    tools/ab_matrix.py judge    suite.toml --out <dir>           # слепое N-way судейство через agy/claude/opencode
    tools/ab_matrix.py report   suite.toml --out <dir>           # пересобрать report.md и summary.json
    tools/ab_matrix.py cleanup  suite.toml                       # удалить временные git worktree

Прогоны идут в отдельных detached git worktree и с изолированным LLM_LOOP_HOME (gitignored каталоги
`.venv` / `node_modules` подключаются симлинками содержимого и делят кеши с основным репозиторием).
Для impl-фазы принудительно фиксируются LLM_LOOP_IMPL_MODEL, LLM_LOOP_ESCALATE_MODEL (= модель кандидата)
и LLM_LOOP_REUSE_GREEN_CHECKS=0. Повторный запуск безопасен: готовые ячейки пропускаются.
"""
import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from pathlib import Path

TOOL = Path(__file__).resolve().parent.parent / "bin" / "llm-loop"
SEVERITIES = ("blocker", "major", "minor", "nit")
LABELS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
DEFAULT_SYMLINK_IGNORED = (".venv", "node_modules")
FAILED_STATUSES = ("ERROR", "INFRA", "SAFETY", None)
VALID_PHASES = ("impl", "review")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
OPENCODE_MAX_PROMPT_BYTES = 120_000

IMPL_JUDGE_PROMPT = """Несколько исполнителей независимо реализовали одно и то же задание в одном и том же репозитории
(код в рабочем каталоге перед тобой — состояние ДО изменений). Ниже задание и итоговые diff кандидатов
с анонимными метками ({labels}). Кто написал какой вариант — неизвестно.

Оценивай по существу, а не по длине:
1. Соответствие заданию и всем критериям готовности (не пропущены ли требования, нет ли скрытых упрощений).
2. Корректность логики, граничные случаи, обработка ошибок, риск регрессий.
3. Качество тестов (проверяют ли поведение и граничные случаи, не ослаблены ли существующие тесты).
4. Дисциплина области (нет ли лишних правок вне задачи) и простота/читаемость решения.
Для проверки контекста и контрактов читай файлы репозитория (read_file / git show / git log).

=== ЗАДАНИЕ ===
{task}

{candidates_block}

=== ОТВЕТ ===
Коротко (до 20 строк): по каждому кандидату — главные достоинства, баги/пробелы и почему итоговый порядок именно такой.
Последними ПЯТЬЮ строками, строго в таком формате (используй только метки {labels}):
SCORES: {scores_fmt}
ISSUES: {issues_fmt}
RANKING: <лучший> > <следующий> ... (равных соединяй через `=`, например: B > A = C > D)
WINNER: <метка лучшего или TIE>
CONFIDENCE: high|medium|low
"""

REVIEW_JUDGE_PROMPT = """Несколько ревьюеров независимо просмотрели один и тот же diff в одном и том же репозитории
(код в рабочем каталоге перед тобой — состояние ПОСЛЕ применения этого diff, в точности то, что видели ревьюеры).
Ниже задание, diff и ревью кандидатов с анонимными метками ({labels}). Кто написал какое ревью — неизвестно.

Оценивай по существу:
1. Проверь находки каждого ревьюера по реальному коду (read_file / git diff / git show) — настоящие ли они?
2. Выдели ложные находки (галлюцинации, неверное чтение кода, несуществующие баги) и воду.
3. Что существенное (blocker/major — реальные баги, нарушения контракта/спеки, безопасность) один нашёл, а другие пропустили?
4. Адекватна ли severity и итоговый вердикт (APPROVE vs CHANGES_REQUESTED)? Формат и длина — вторичны.

=== ЗАДАНИЕ ===
{task}

=== DIFF ===
{diff}

{candidates_block}

=== ОТВЕТ ===
Коротко (до 22 строк): какие находки подтвердились по коду, какие ложные, какие реальные баги пропущены каждым кандидатом.
Последними СЕМЬЮ строками, строго в таком формате (используй только метки {labels}):
REAL_MAJOR: {counts_fmt}
REAL_MINOR: {counts_fmt}
FALSE: {counts_fmt}
SCORES: {scores_fmt}
RANKING: <лучший> > <следующий> ... (равных соединяй через `=`, например: B > A = C)
WINNER: <метка лучшего или TIE>
CONFIDENCE: high|medium|low
"""


def llm_loop_bin():
    """Бинарник llm-loop этого репозитория (можно переопределить LLM_LOOP_BIN в тестах)."""
    return os.environ.get("LLM_LOOP_BIN") or str(TOOL)


def sh(*cmd, cwd=None, check=True, env=None, input=None, timeout=None):
    return subprocess.run(
        cmd, cwd=cwd, check=check, capture_output=True, text=True, env=env, input=input, timeout=timeout
    )


def log(msg):
    print(f"[ab-matrix {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def expand(path_str):
    return Path(path_str).expanduser().resolve()


def repo_slug(repo_path):
    p = Path(repo_path).resolve()
    h = hashlib.sha1(str(p).encode()).hexdigest()[:8]
    return f"{p.name}-{h}"


def worktree_path(worktree_root, repo_path):
    """Сохраняет точное имя каталога репозитория (basename), изолируя коллизии через хеш родителя:
    <worktree_root>/<sha1[:8]>/<repo.name>. Это важно для скриптов, проверяющих `../<repo.name>/...`."""
    p = Path(repo_path).resolve()
    h = hashlib.sha1(str(p).encode()).hexdigest()[:8]
    return Path(worktree_root) / h / p.name


_DL_MOD = None


def load_dl():
    """Загружает bin/llm-loop как модуль с кэшированием ради общих промптов, парсеров и read-only настроек."""
    global _DL_MOD
    if _DL_MOD is None:
        loader = importlib.machinery.SourceFileLoader("llm_loop_ab_mod", str(TOOL))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(mod)
        _DL_MOD = mod
    return _DL_MOD


def parse_model_spec(spec):
    """Разбирает спецификацию `agy[:model]`, `claude[:model]`, `opencode:prov/model` или `prov/model`."""
    spec = (spec or "").strip()
    for prefix in ("agy", "claude", "opencode"):
        if spec == prefix:
            if prefix == "opencode":
                raise ValueError("opencode требует модель вида провайдер/модель")
            return prefix, ""
        if spec.startswith(prefix + ":"):
            model = spec[len(prefix) + 1:].strip()
            if prefix == "opencode" and "/" not in model:
                raise ValueError(f"opencode требует провайдер/модель, получено: {spec!r}")
            return prefix, model
    if "/" in spec:
        return "opencode", spec
    raise ValueError(f"непонятная спецификация модели {spec!r}: ожидается agy:<m>, claude:<m> или prov/model")


def clean_child_env(wt, strip_llm_loop=False, git_guard=None):
    """Чистое окружение дочерних процессов без сессионных переменных клиентов/оркестратора.
    При strip_llm_loop=True снимает унаследованные LLM_LOOP_*; при git_guard ставит обёртку git первой в PATH
    и выставляет stateless-контракт роли ревьюера (LLM_LOOP_RUN=1, LLM_LOOP_ROLE=reviewer)."""
    drop_prefixes = ("ANTHROPIC_", "ANTIGRAVITY_", "CLAUDE_CODE_")
    if strip_llm_loop:
        drop_prefixes = drop_prefixes + ("LLM_LOOP_",)
    drop_names = {
        "CLAUDECODE",
        "OPENCODE_CONFIG",
        "OPENCODE_CONFIG_CONTENT",
        "TOKEN_PLAN_API_KEY",
        "LLM_LOOP_EPIC_AUTOCOMPACT",
        "LLM_LOOP_RUN",
        "LLM_LOOP_ROLE",
        "LLM_LOOP_UNLOCK",
        "LLM_LOOP_TURN",
    }
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith(drop_prefixes) and k not in drop_names
    }
    env["PWD"] = str(wt)
    if git_guard is not None:
        env["LLM_LOOP_RUN"] = "1"
        env["LLM_LOOP_ROLE"] = "reviewer"
        env["PATH"] = str(git_guard) + os.pathsep + env.get("PATH", "")
    return env


def kill_proc_group(proc, grace_s=3.0):
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        proc.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass


def run_grouped(cmd, cwd, env, timeout_s, shell=False, grace_s=5.0):
    """Запускает процесс в отдельной группе: при таймауте гасит всю группу (SIGTERM → SIGKILL), не оставляя сирот."""
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, shell=shell,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout_s)
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    except subprocess.TimeoutExpired:
        kill_proc_group(proc, grace_s=grace_s)
        try:
            out, err = proc.communicate(timeout=2)
        except Exception:
            out, err = "", ""
        raise subprocess.TimeoutExpired(cmd, timeout_s, output=out, stderr=err)
    finally:
        kill_proc_group(proc, grace_s=1.0)


def zero_tokens():
    return {"input": 0, "output": 0, "reasoning": 0, "cache_read": 0, "cache_write": 0}


def add_tokens(dst, src):
    for k in zero_tokens():
        dst[k] = (dst.get(k) or 0) + (src.get(k) or 0)
    return dst


def count_findings(text):
    out = dict.fromkeys(SEVERITIES, 0)
    if not text:
        return out
    for line in text.splitlines():
        if re.match(r"[\s#>*_`\-\[]*F\d+\b", line):
            m = re.search(r"\b(blocker|major|minor|nit)\b", line, re.I)
            if m:
                out[m.group(1).lower()] += 1
    return out


def fmt_findings(f):
    return "?" if not f else "/".join(str(f.get(s, 0)) for s in SEVERITIES)


def fmt_k(n):
    if not n:
        return "0"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(int(n))


def free_gb(path):
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free / 1e9


def drop_stale_test_binaries(target):
    deps = Path(target) / "debug" / "deps"
    freed = 0
    if deps.is_dir():
        for p in deps.iterdir():
            if p.is_file() and not p.suffix and os.access(p, os.X_OK) and p.stat().st_size > 10_000_000:
                freed += p.stat().st_size
                try:
                    p.unlink()
                except OSError:
                    pass
    return freed / 1e9


def is_rust_repo(repo, repo_cfg):
    if "rust" in repo_cfg:
        return bool(repo_cfg["rust"])
    if (repo / "Cargo.toml").exists():
        return True
    cfg_file = repo / ".llm-loop.toml"
    return cfg_file.exists() and "cargo " in cfg_file.read_text(errors="replace")


def journal_of(repo):
    env = {k: v for k, v in os.environ.items() if k != "LLM_LOOP_HOME"}
    return Path(sh(llm_loop_bin(), "home", cwd=repo, env=env).stdout.strip())


def validate_safe_rel(rel, field_name):
    p = Path(rel)
    if not rel or p.is_absolute() or ".." in p.parts:
        raise ValueError(f"{field_name}: допустим только относительный путь внутри репозитория: {rel!r}")
    return rel


def validate_safe_id(val, field_name):
    if not isinstance(val, str) or not SAFE_ID_RE.match(val) or val in (".", ".."):
        raise ValueError(f"некорректный {field_name}: {val!r} (разрешены [A-Za-z0-9._-])")
    return val


def load_manifest(path):
    raw = tomllib.loads(Path(path).read_text())
    suite = {
        "path": str(Path(path).resolve()),
        "name": raw.get("name") or Path(path).stem,
        "worktree_root": expand(raw.get("worktree_root") or "~/.cache/llm-loop-ab-wt"),
        "cargo_target_root": expand(raw.get("cargo_target_root") or "~/.cache/llm-loop-ab-target"),
        "min_free_gb": float(raw.get("min_free_gb", 15)),
        "salt": str(raw.get("salt") or raw.get("name") or "ab-matrix-v1"),
        "impl": raw.get("impl") or {},
        "review": raw.get("review") or {},
        "judge": raw.get("judge") or {},
        "repos": {},
        "tasks": raw.get("tasks") or [],
    }
    for r in (raw.get("repos") or []):
        if not r.get("repo"):
            raise ValueError("в [[repos]] обязателен ключ repo")
        for fld in ("symlink_ignored", "copy_ignored"):
            for rel in (r.get(fld) or []):
                validate_safe_rel(rel, fld)
        suite["repos"][str(expand(r["repo"]))] = r
    if not suite["tasks"]:
        raise ValueError("в манифесте нет ни одного [[tasks]]")
    seen_ids = set()
    for t in suite["tasks"]:
        tid = validate_safe_id(t.get("id"), "task id")
        if tid in seen_ids:
            raise ValueError(f"дублирующийся task id: {tid!r}")
        seen_ids.add(tid)
        if not t.get("repo") or not t.get("run"):
            raise ValueError(f"в задаче {tid!r} обязательны repo и run")
        validate_safe_id(t["run"], f"tasks[{tid}].run")
        phases = list(t.get("phases") or VALID_PHASES)
        bad_p = [p for p in phases if p not in VALID_PHASES]
        if bad_p or not phases:
            raise ValueError(f"в задаче {tid!r} недопустимые phases: {phases!r}")
        t["repo_path"] = expand(t["repo"])
        t["phases"] = phases
    for phase in VALID_PHASES:
        cands = suite[phase].get("candidates") or []
        cids = set()
        for c in cands:
            cid = validate_safe_id(c.get("id"), f"{phase} candidate id")
            if cid in cids:
                raise ValueError(f"дублирующийся candidate id в [{phase}]: {cid!r}")
            cids.add(cid)
            if not c.get("model"):
                raise ValueError(f"в [{phase}] у кандидата {cid!r} обязателен model")
            parse_model_spec(c["model"])
            if c.get("escalate_model"):
                parse_model_spec(c["escalate_model"])
    if suite["impl"].get("review_models"):
        for m in suite["impl"]["review_models"]:
            parse_model_spec(m)
    if suite["judge"].get("model"):
        parse_model_spec(suite["judge"]["model"])
    return suite


def check_diff0_applies(repo, parent, diff0_path):
    """Read-only проверка применимости diff-0.patch к parent через временный GIT_INDEX_FILE."""
    with tempfile.TemporaryDirectory() as td:
        idx = Path(td) / "index"
        env = {**os.environ, "GIT_INDEX_FILE": str(idx)}
        rt = sh("git", "read-tree", parent, cwd=repo, env=env, check=False)
        if rt.returncode != 0:
            return False, rt.stderr.strip()[:200]
        chk = sh("git", "apply", "--cached", "--check", "--whitespace=nowarn", str(diff0_path),
                 cwd=repo, env=env, check=False)
        return chk.returncode == 0, chk.stderr.strip()[:200]


def iter_journal_run_dirs(journal):
    """Обходит не-симлинковые каталоги запусков jdir/* и jdir/wt/*/* с обычным result.json."""
    j = Path(journal)
    if not j.is_dir() or j.is_symlink():
        return []
    dirs = []
    for d in j.iterdir():
        if d.name == "wt" or d.is_symlink() or not d.is_dir():
            continue
        res = d / "result.json"
        if res.is_file() and not res.is_symlink():
            dirs.append(d)
    wt_root = j / "wt"
    if wt_root.is_dir() and not wt_root.is_symlink():
        for slot in wt_root.iterdir():
            if slot.is_symlink() or not slot.is_dir():
                continue
            for d in slot.iterdir():
                if d.is_symlink() or not d.is_dir():
                    continue
                res = d / "result.json"
                if res.is_file() and not res.is_symlink():
                    dirs.append(d)
    return sorted(dirs, key=lambda d: (d.name, str(d)))


def resolve_journal_run_dir(journal, run_name, task_id):
    """Разрешает имя запуска или короткое имя слота <name> строго внутри jdir без load_dl() и без проверки cwd."""
    raw = str(run_name).strip()
    j = Path(journal)
    if not raw or raw in (".", "..") or "/" in raw or "\\" in raw:
        raise RuntimeError(f"{task_id}: запуск не найден: {j / raw / 'result.json'}")
    runs = iter_journal_run_dirs(j)
    matches = [d for d in runs if d.name == raw]
    if len(matches) > 1:
        raise RuntimeError(f"{task_id}: неоднозначное имя запуска {raw!r}: {', '.join(str(m) for m in matches)}")
    if len(matches) == 1:
        return matches[0].resolve()
    wt_root = j / "wt"
    slot_dir = wt_root / raw
    if (not j.is_symlink() and wt_root.is_dir() and not wt_root.is_symlink()
            and slot_dir.is_dir() and not slot_dir.is_symlink()):
        slot_runs = [d for d in runs if d.parent == slot_dir]
        if slot_runs:
            slot_runs.sort(key=lambda d: (d.name, str(d)))
            return slot_runs[-1].resolve()
    raise RuntimeError(f"{task_id}: запуск не найден: {j / raw / 'result.json'}")


def resolve_task(task, verify_diff0=False):
    """Загружает метаданные исходного запуска из журнала репозитория и проверяет git-коммиты."""
    repo = task["repo_path"]
    if not (repo / ".git").exists():
        raise RuntimeError(f"{task['id']}: репозиторий не найден: {repo}")
    jdir = journal_of(repo)
    run_dir = resolve_journal_run_dir(jdir, task["run"], task["id"])
    res_file = run_dir / "result.json"
    if res_file.is_symlink() or not res_file.is_file():
        raise RuntimeError(f"{task['id']}: запуск не найден: {res_file}")
    orig = json.loads(res_file.read_text())
    if not isinstance(orig, dict):
        raise RuntimeError(f"{task['id']}: некорректный result.json: {res_file}")
    cur_name, last = run_dir.name, orig
    if not last.get("commit"):
        all_runs = []
        for d in iter_journal_run_dirs(jdir):
            rp = d / "result.json"
            try:
                data = json.loads(rp.read_text())
                if isinstance(data, dict):
                    all_runs.append((d.name, d, data))
            except (OSError, ValueError):
                pass
        visited = {run_dir.resolve()}
        cur_parent = run_dir.parent.resolve()
        while not last.get("commit"):
            nxt = [
                (n, d, x) for n, d, x in all_runs
                if isinstance(x, dict)
                and x.get("continued_from") == cur_name
                and d.parent.resolve() == cur_parent
                and d.resolve() not in visited
            ]
            if not nxt:
                raise RuntimeError(f"{task['id']}: у запуска {task['run']} нет коммита в цепочке")
            cur_name, cur_dir, last = nxt[-1]
            visited.add(cur_dir.resolve())
    commit = last["commit"]
    p_chk = sh("git", "rev-parse", "--verify", f"{commit}^", cwd=repo, check=False)
    if p_chk.returncode != 0:
        raise RuntimeError(f"{task['id']}: родитель коммита {commit[:8]} не найден в git")
    orig_head = orig.get("head")
    if (isinstance(orig_head, str) and orig_head
            and sh("git", "rev-parse", "--verify", f"{orig_head}^{{commit}}", cwd=repo, check=False).returncode == 0):
        parent = orig_head
    else:
        parent = p_chk.stdout.strip()
    task_file = run_dir / "task.md"
    if not task_file.exists():
        raise RuntimeError(f"{task['id']}: нет task.md в {run_dir}")
    task_text = task_file.read_text()
    raw_refs = set(re.findall(r"/home/[^\s`\"'),]+", task_text))
    missing_refs = sorted({
        cleaned for ref in raw_refs
        if (cleaned := ref.rstrip(".:;]")) and not Path(cleaned).exists()
    })
    diff0 = run_dir / "diff-0.patch"
    rev1 = run_dir / "review-1.md"
    if "review" in task["phases"] and not diff0.exists():
        raise RuntimeError(f"{task['id']}: для фазы review нужен diff-0.patch в {run_dir}")
    diff0_ok, diff0_err = (check_diff0_applies(repo, parent, diff0) if (verify_diff0 and diff0.exists()) else (True, ""))
    title = sh("git", "log", "-1", "--format=%s", commit, cwd=repo).stdout.strip()
    return {
        **task,
        "journal_dir": jdir,
        "run_dir": run_dir,
        "orig": orig,
        "commit": commit,
        "parent": parent,
        "title": title,
        "task_text": task_text,
        "missing_refs": missing_refs,
        "diff0_path": diff0 if diff0.exists() else None,
        "diff0_kb": (diff0.stat().st_size // 1024) if diff0.exists() else 0,
        "diff0_ok": diff0_ok,
        "diff0_err": diff0_err,
        "rev1_path": rev1 if rev1.exists() else None,
        "orig_findings": count_findings(rev1.read_text()) if rev1.exists() else None,
    }


def ensure_worktree(repo, wt, rev, repo_cfg):
    if not wt.exists():
        wt.parent.mkdir(parents=True, exist_ok=True)
        sh("git", "worktree", "add", "-q", "--detach", str(wt), rev, cwd=repo)
        log(f"worktree создан: {wt}")
    reset_worktree(wt, rev)
    link_names = list(DEFAULT_SYMLINK_IGNORED) + list(repo_cfg.get("symlink_ignored") or [])
    for rel in dict.fromkeys(link_names):
        validate_safe_rel(rel, "symlink_ignored")
        src, dst = repo / rel, wt / rel
        if not src.exists() or dst.exists() or dst.is_symlink():
            continue
        probe = f"{rel.rstrip('/')}/" if src.is_dir() else rel
        if sh("git", "check-ignore", "-q", "--", probe, cwd=wt, check=False).returncode != 0:
            continue
        if src.is_dir():
            dst.mkdir(parents=True, exist_ok=True)
            for child in src.iterdir():
                c_dst = dst / child.name
                if not c_dst.exists() and not c_dst.is_symlink():
                    c_dst.symlink_to(child)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.symlink_to(src)
    for rel in (repo_cfg.get("copy_ignored") or []):
        validate_safe_rel(rel, "copy_ignored")
        src, dst = repo / rel, wt / rel
        if not src.exists() or dst.exists():
            continue
        probe = f"{rel.rstrip('/')}/" if src.is_dir() else rel
        if sh("git", "check-ignore", "-q", "--", probe, cwd=wt, check=False).returncode != 0:
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)


def reset_worktree(wt, rev):
    sh("git", "checkout", "-q", "--detach", "--force", rev, cwd=wt)
    sh("git", "reset", "-q", "--hard", cwd=wt)
    sh("git", "clean", "-qfd", cwd=wt)


def apply_diff0(wt, parent, diff0_path):
    """Готовит дерево строго как видел исходный ревьюер: parent + diff-0.patch.
    При неудаче не откатывается молча на финальный коммит (иначе дерево разойдётся с diff-0.patch)."""
    reset_worktree(wt, parent)
    res = sh("git", "apply", "--whitespace=nowarn", str(diff0_path), cwd=wt, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"diff-0.patch не применился к {parent[:8]}: {res.stderr.strip()[:240]}")
    return sh("git", "diff", "--stat=120", cwd=wt).stdout


def run_agy_readonly(dl, prompt, wt, model, raw_path, timeout_s, conversation=None):
    """Неинтерактивный read-only вызов agy в --sandbox через stream-json stdin/stdout."""
    cmd = [
        "agy",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--sandbox",
        "--settings", json.dumps(dl.reviewer_agy_settings()),
    ]
    if model:
        cmd += ["--model", model]
    if conversation:
        cmd += ["--conversation", conversation]
    payload = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
    env = clean_child_env(wt, git_guard=dl.git_guard_dir())
    start = time.monotonic()
    proc = subprocess.Popen(
        cmd, cwd=wt, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env, start_new_session=True,
    )
    try:
        out, err = proc.communicate(payload, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        kill_proc_group(proc)
        try:
            out, err = proc.communicate(timeout=2)
        except Exception:
            out, err = "", ""
        raw_path.write_text(out or "")
        raise RuntimeError(f"agy таймаут {timeout_s} с")
    finally:
        kill_proc_group(proc)
    wall = time.monotonic() - start
    raw_path.write_text(out or "")
    if proc.returncode != 0:
        raise RuntimeError(f"agy rc={proc.returncode}: {(err or out).strip()[:400]}")
    result = None
    for line in (out or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("event") == "result":
            result = ev.get("result")
    if not isinstance(result, dict):
        raise RuntimeError(f"agy не вернул result: {(err or out).strip()[:400]}")
    status, text = result.get("status"), result.get("response")
    if status != "SUCCESS" or not isinstance(text, str) or not text.strip():
        raise RuntimeError(f"agy status={status!r}, пустой ответ")
    return text, {
        "wall_s": round(wall, 1),
        "tokens": dl.agy_tokens(result.get("usage")),
        "cost_usd": 0.0,
        "conversation_id": result.get("conversation_id"),
    }


def run_claude_readonly(dl, prompt, wt, model, raw_path, timeout_s, budget_usd=5.0):
    """Неинтерактивный read-only вызов claude -p (резервный транспорт для ревьюера/судьи)."""
    cmd = [
        "claude", "-p", "--output-format", "json",
        "--permission-mode", "dontAsk", "--no-session-persistence",
        "--setting-sources", "user", "--strict-mcp-config",
        "--max-budget-usd", str(budget_usd),
        f"--allowedTools={dl.REVIEWER_TOOLS}",
        f"--disallowedTools={dl.REVIEWER_DENY}",
    ]
    if model:
        cmd += ["--model", model]
    env = clean_child_env(wt, git_guard=dl.git_guard_dir())
    start = time.monotonic()
    proc = subprocess.Popen(
        cmd, cwd=wt, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env, start_new_session=True,
    )
    try:
        out, err = proc.communicate(prompt, timeout=timeout_s)
    except subprocess.TimeoutExpired:
        kill_proc_group(proc)
        raise RuntimeError(f"claude таймаут {timeout_s} с")
    finally:
        kill_proc_group(proc)
    wall = time.monotonic() - start
    raw_path.write_text(out or "")
    try:
        data = json.loads(out)
    except ValueError:
        raise RuntimeError(f"claude не вернул JSON (rc={proc.returncode}): {err.strip()[:300]}")
    if data.get("is_error") or not data.get("result"):
        raise RuntimeError(f"claude ошибка: {data.get('result') or err.strip()[:300]}")
    return data["result"], {
        "wall_s": round(wall, 1),
        "tokens": dl.claude_tokens(data.get("usage")),
        "cost_usd": float(data.get("total_cost_usd") or 0.0),
        "conversation_id": None,
    }


def run_opencode_readonly(dl, prompt, wt, model, raw_path, timeout_s, tag, session=None):
    """Неинтерактивный read-only вызов opencode с таймером на зависший stdout, без дедлока stderr и с retire_session."""
    if len(prompt.encode("utf-8")) > OPENCODE_MAX_PROMPT_BYTES:
        raise RuntimeError(
            f"opencode: промпт {len(prompt.encode('utf-8'))} Б превышает лимит argv Linux "
            f"({OPENCODE_MAX_PROMPT_BYTES} Б); используйте транспорт agy или claude"
        )
    env = clean_child_env(wt, git_guard=dl.git_guard_dir())
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(dl.reviewer_config(dl.mcp_server_names()))
    cmd = ["opencode", "run", "--standalone", "--auto", "--format", "json", "--archived",
           "-m", model, "--title", f"ab-matrix: {tag}"]
    if session:
        cmd += ["--session", session]
    cmd.append(prompt)
    texts, cost, tokens, sid = {}, 0.0, zero_tokens(), session
    stderr_path = raw_path.with_suffix(".stderr.log")
    timed_out = threading.Event()
    start = time.monotonic()
    with open(raw_path, "w") as raw, open(stderr_path, "w") as err_f:
        proc = subprocess.Popen(
            cmd, cwd=wt, stdout=subprocess.PIPE, stderr=err_f, stdin=subprocess.DEVNULL,
            text=True, env=env, start_new_session=True,
        )
        timer = threading.Timer(timeout_s, lambda: (timed_out.set(), kill_proc_group(proc)))
        timer.daemon = True
        timer.start()
        failed = False
        try:
            for line in proc.stdout:
                raw.write(line)
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("sessionID"):
                    sid = ev["sessionID"]
                part = ev.get("part") or {}
                if part.get("type") == "text":
                    texts[part.get("messageID")] = part.get("text", "")
                elif part.get("type") == "step-finish":
                    cost += float(part.get("cost", 0) or 0)
                    t = part.get("tokens") or {}
                    cache = t.get("cache") or {}
                    add_tokens(tokens, {
                        "input": t.get("input", 0) or 0,
                        "output": t.get("output", 0) or 0,
                        "reasoning": t.get("reasoning", 0) or 0,
                        "cache_read": cache.get("read", 0) or 0,
                        "cache_write": cache.get("write", 0) or 0,
                    })
                elif ev.get("type") == "error":
                    failed = True
                    err = ev.get("error")
                    raise RuntimeError(err.get("message", err) if isinstance(err, dict) else str(err))
            proc.wait(timeout=max(1.0, timeout_s - (time.monotonic() - start)))
            if timed_out.is_set():
                failed = True
                raise RuntimeError(f"opencode таймаут {timeout_s} с")
        except subprocess.TimeoutExpired:
            failed = True
            kill_proc_group(proc)
            raise RuntimeError(f"opencode таймаут {timeout_s} с")
        except BaseException:
            failed = True
            raise
        finally:
            timer.cancel()
            kill_proc_group(proc)
            if failed and sid and hasattr(dl, "retire_session"):
                try:
                    dl.retire_session(sid)
                except Exception:
                    pass
    wall = time.monotonic() - start
    if proc.returncode != 0:
        if sid and hasattr(dl, "retire_session"):
            try:
                dl.retire_session(sid)
            except Exception:
                pass
        tail = stderr_path.read_text(errors="replace").strip()[-300:]
        raise RuntimeError(f"opencode rc={proc.returncode}: {tail}")
    text = list(texts.values())[-1] if texts else ""
    if not text:
        raise RuntimeError("opencode не вернул текст")
    return text, {"wall_s": round(wall, 1), "tokens": tokens, "cost_usd": cost, "session_id": sid}


def run_readonly_model(dl, spec, prompt, wt, raw_path, timeout_s, tag, nudge_review=False):
    """Единая точка запуска read-only модели (agy / claude / opencode) с симметричным догоном формата."""
    transport, model = parse_model_spec(spec)
    if transport == "agy":
        text, meta = run_agy_readonly(dl, prompt, wt, model, raw_path, timeout_s)
        if nudge_review and dl.needs_format_nudge(text, "review-1") and meta.get("conversation_id"):
            fmt_raw = raw_path.with_name(raw_path.stem + "-fmt.json")
            fmt_text, fmt_meta = run_agy_readonly(
                dl, dl.REVIEW_FMT_NUDGE, wt, model, fmt_raw, min(timeout_s, 600),
                conversation=meta["conversation_id"],
            )
            delta = {k: max(fmt_meta["tokens"][k] - meta["tokens"][k], 0) for k in zero_tokens()}
            add_tokens(meta["tokens"], delta)
            meta["wall_s"] = round(meta["wall_s"] + fmt_meta["wall_s"], 1)
            meta["format_nudged"] = True
            text = f"{text}\n\n{fmt_text}"
        return text, meta
    if transport == "claude":
        return run_claude_readonly(dl, prompt, wt, model, raw_path, timeout_s)
    if transport == "opencode":
        text, meta = run_opencode_readonly(dl, prompt, wt, model, raw_path, timeout_s, tag)
        if nudge_review and dl.needs_format_nudge(text, "review-1") and meta.get("session_id"):
            fmt_raw = raw_path.with_name(raw_path.stem + "-fmt.jsonl")
            fmt_text, fmt_meta = run_opencode_readonly(
                dl, dl.REVIEW_FMT_NUDGE, wt, model, fmt_raw, min(timeout_s, 600),
                f"{tag}-fmt", session=meta["session_id"],
            )
            add_tokens(meta["tokens"], fmt_meta["tokens"])
            meta["cost_usd"] += fmt_meta["cost_usd"]
            meta["wall_s"] = round(meta["wall_s"] + fmt_meta["wall_s"], 1)
            meta["format_nudged"] = True
            text = f"{text}\n\n{fmt_text}"
        return text, meta
    raise ValueError(f"неизвестный транспорт {transport!r}")


def merge_impl_results(first_res, cont_res):
    """Суммирует метрики первого запуска (INFRA) и --continue, не теряя время/токены/check_fixes первого хода."""
    if not cont_res:
        return first_res
    merged = dict(cont_res)
    t1, t2 = first_res.get("timings") or {}, cont_res.get("timings") or {}
    merged["timings"] = {
        k: round(float(t1.get(k) or 0) + float(t2.get(k) or 0), 1)
        for k in set(t1) | set(t2)
    }
    for tok_key in ("tokens", "executor_tokens", "review_tokens"):
        acc = zero_tokens()
        add_tokens(acc, first_res.get(tok_key) or {})
        add_tokens(acc, cont_res.get(tok_key) or {})
        merged[tok_key] = acc
    merged["cost_usd"] = float(first_res.get("cost_usd") or 0) + float(cont_res.get("cost_usd") or 0)
    merged["check_fixes"] = int(first_res.get("check_fixes") or 0) + int(cont_res.get("check_fixes") or 0)
    merged["rounds"] = int(first_res.get("rounds") or 0) + int(cont_res.get("rounds") or 0)
    merged["first_checks_rc"] = first_res.get("checks_rc") if first_res.get("checks_rc") is not None else cont_res.get("checks_rc")
    merged["first_check_fixes"] = int(first_res.get("check_fixes") or 0)
    if not (cont_res.get("verdicts") or []) and first_res.get("verdicts"):
        merged["verdicts"] = first_res["verdicts"]
    return merged


def run_impl_cell(task, cand, suite, wt, repo_cfg, cell_dir, out_dir):
    """Один прогон исполнителя через `llm-loop run` в изолированном LLM_LOOP_HOME и своей группе процессов."""
    cell_dir.mkdir(parents=True, exist_ok=True)
    task_file = cell_dir / "task.md"
    task_file.write_text(task["task_text"])
    reset_worktree(wt, task["parent"])

    env = clean_child_env(wt, strip_llm_loop=True)
    env["LLM_LOOP_HOME"] = str(out_dir / "llm-loop-home")
    env["LLM_LOOP_IMPL_MODEL"] = cand["model"]
    env["LLM_LOOP_ESCALATE_MODEL"] = cand.get("escalate_model") or cand["model"]
    env["LLM_LOOP_REUSE_GREEN_CHECKS"] = "0"
    env["LLM_LOOP_GATE_REVIEW_MODELS"] = ""
    impl_cfg = suite["impl"]
    if impl_cfg.get("review_transport"):
        rt = str(impl_cfg["review_transport"])
        env["LLM_LOOP_REVIEW_TRANSPORT"] = rt
        env["LLM_LOOP_REVIEW_MODEL"] = str(impl_cfg.get("review_model", ""))
        env["LLM_LOOP_REVIEW_MODELS"] = ",".join(str(m) for m in (impl_cfg.get("review_models") or [])) if rt == "dual" else ""
    elif impl_cfg.get("review_models"):
        env["LLM_LOOP_REVIEW_MODELS"] = ",".join(str(m) for m in impl_cfg["review_models"])
    if impl_cfg.get("review_timeout"):
        env["LLM_LOOP_REVIEW_TIMEOUT"] = str(impl_cfg["review_timeout"])
    check_cmd = repo_cfg.get("check_cmd") or task["orig"].get("check_cmd")
    if check_cmd:
        env["LLM_LOOP_CHECK_CMD"] = str(check_cmd)

    if is_rust_repo(task["repo_path"], repo_cfg):
        target = suite["cargo_target_root"] / repo_slug(task["repo_path"])
        target.mkdir(parents=True, exist_ok=True)
        env["CARGO_TARGET_DIR"] = str(target)
        env["CARGO_PROFILE_DEV_DEBUG"] = "line-tables-only"
        env["CARGO_INCREMENTAL"] = "0"
        drop_stale_test_binaries(target)

    oargs = task["orig"].get("args") or {}
    rounds = int(impl_cfg.get("rounds", 2))
    bin_path = llm_loop_bin()
    cmd = [bin_path, "run", "-f", str(task_file), "--rounds", str(rounds)]
    for s in oargs.get("scope") or []:
        cmd += ["--scope", s]
    for u in oargs.get("unlock") or []:
        cmd += ["--unlock", u]

    start = time.monotonic()
    timeout_s = int(impl_cfg.get("timeout_s", 5400))
    try:
        p = run_grouped(cmd, cwd=wt, env=env, timeout_s=timeout_s)
    except subprocess.TimeoutExpired as e:
        wall = time.monotonic() - start
        (cell_dir / "run.log").write_text(f"TIMEOUT {timeout_s}s\n{e.output or ''}\n--- stderr ---\n{e.stderr or ''}")
        reset_worktree(wt, task["parent"])
        meta = {
            "phase": "impl", "task_id": task["id"], "repo": task["repo_path"].name,
            "stack": task.get("stack", "?"), "candidate_id": cand["id"], "model": cand["model"],
            "status": "ERROR", "error": f"таймаут llm-loop run ({timeout_s} с)",
            "wall_s": round(wall, 1), "final_diff_bytes": 0,
        }
        (cell_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
        return meta

    (cell_dir / "run.log").write_text(p.stdout + "\n--- stderr ---\n" + p.stderr)
    m = re.search(r"artifacts: (\S+)", p.stdout)
    first_run_dir = Path(m.group(1)) if m else None
    first_res = json.loads((first_run_dir / "result.json").read_text()) if (first_run_dir and (first_run_dir / "result.json").exists()) else None
    run_dir, res = first_run_dir, first_res

    if first_res and first_res.get("status") == "INFRA":
        log(f"  [impl:{task['id']}/{cand['id']}] INFRA: {first_res.get('reason', '')[:100]}; пробую --continue")
        try:
            p2 = run_grouped([bin_path, "run", "--continue", str(first_run_dir)], cwd=wt, env=env, timeout_s=timeout_s)
            (cell_dir / "run-continue.log").write_text(p2.stdout + "\n--- stderr ---\n" + p2.stderr)
            m2 = re.search(r"artifacts: (\S+)", p2.stdout)
            if m2 and (Path(m2.group(1)) / "result.json").exists():
                run_dir = Path(m2.group(1))
                res = merge_impl_results(first_res, json.loads((run_dir / "result.json").read_text()))
        except subprocess.TimeoutExpired as e:
            (cell_dir / "run-continue.log").write_text(f"TIMEOUT {timeout_s}s on --continue\n{e.output or ''}\n--- stderr ---\n{e.stderr or ''}")

    wall = time.monotonic() - start
    sh("git", "add", "-A", cwd=wt)
    final_patch = sh("git", "diff", "--cached", "--no-color", "-D", task["parent"], cwd=wt).stdout
    sh("git", "reset", "-q", cwd=wt)
    (cell_dir / "final.patch").write_text(final_patch)

    if not res:
        meta = {
            "phase": "impl", "task_id": task["id"], "repo": task["repo_path"].name,
            "stack": task.get("stack", "?"), "candidate_id": cand["id"], "model": cand["model"],
            "status": "ERROR", "error": (p.stderr or p.stdout)[-500:],
            "wall_s": round(wall, 1), "final_diff_bytes": len(final_patch.encode()),
        }
        (cell_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
        return meta

    for fname in ("diff-0.patch", "review-1.md"):
        for src_dir in (run_dir, first_run_dir):
            if src_dir and (src_dir / fname).exists():
                shutil.copy2(src_dir / fname, cell_dir / fname)
                break

    v0 = (res.get("verdicts") or [{}])[0]
    timings = res.get("timings") or {}
    rev1_text = (cell_dir / "review-1.md").read_text() if (cell_dir / "review-1.md").exists() else ""
    meta = {
        "phase": "impl",
        "task_id": task["id"],
        "repo": task["repo_path"].name,
        "stack": task.get("stack", "?"),
        "candidate_id": cand["id"],
        "model": cand["model"],
        "escalate_model": env["LLM_LOOP_ESCALATE_MODEL"],
        "status": res.get("status"),
        "checks_rc": res.get("checks_rc"),
        "first_checks_rc": res.get("first_checks_rc", res.get("checks_rc")),
        "first_check_fixes": res.get("first_check_fixes", res.get("check_fixes", 0)),
        "rounds": res.get("rounds", 0),
        "check_fixes": res.get("check_fixes", 0),
        "impl_s": round(float(timings.get("impl") or 0), 1),
        "checks_s": round(float(timings.get("checks") or 0), 1),
        "review_s": round(float(timings.get("review") or 0), 1),
        "wall_s": round(wall, 1),
        "first_verdict": v0.get("verdict"),
        "first_coverage": v0.get("coverage"),
        "findings": count_findings(rev1_text) if rev1_text else None,
        "diff_bytes": res.get("diff_bytes") or 0,
        "final_diff_bytes": len(final_patch.encode()),
        "tokens": res.get("tokens") or zero_tokens(),
        "executor_tokens": res.get("executor_tokens") or zero_tokens(),
        "review_tokens": res.get("review_tokens") or zero_tokens(),
        "cost_usd": res.get("cost_usd") or 0.0,
        "reason": (res.get("reason") or "")[:300],
        "run_dir": str(run_dir),
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    (cell_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    return meta


def read_base_review_rules(repo, base, max_chars=8192):
    """Читает REVIEW.md из базового коммита/дерева репозитория через bin/llm-loop."""
    return load_dl().base_review_rules(base, max_chars=max_chars, root=repo)


def run_review_cell(dl, task, cand, suite, wt, cell_dir):
    """Один прогон ревьюера на точном дереве parent + diff-0.patch без шага исправления."""
    cell_dir.mkdir(parents=True, exist_ok=True)
    diff_text = task["diff0_path"].read_text()
    diff_copy = cell_dir / "diff-0.patch"
    diff_copy.write_text(diff_text)
    try:
        stat = apply_diff0(wt, task["parent"], diff_copy)
    except Exception as e:
        meta = {
            "phase": "review", "task_id": task["id"], "repo": task["repo_path"].name,
            "stack": task.get("stack", "?"), "candidate_id": cand["id"], "model": cand["model"],
            "status": "ERROR", "error": str(e)[:400], "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        (cell_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
        return meta

    report_text = (task["run_dir"] / "impl.md").read_text() if (task["run_dir"] / "impl.md").exists() else ""
    oargs = task["orig"].get("args") or {}
    dl.RUN["out_of_scope"] = task["orig"].get("out_of_scope") or []
    scope = dl.outside_note(type("A", (), {"scope": oargs.get("scope") or []})()) + dl.TASK_SCOPE
    review_rules = read_base_review_rules(wt, task["parent"])
    prompt = dl.REVIEW_PROMPT.format(
        task=task["task_text"], report=report_text, diff=str(diff_copy),
        scope=scope, stat=stat, review_rules=review_rules,
        review_skill=dl.REVIEW_SKILL, respond_skill=dl.RESPOND_SKILL,
    )
    (cell_dir / "prompt.md").write_text(prompt)
    timeout_s = int(suite["review"].get("timeout_s", 2400))
    try:
        text, m = run_readonly_model(
            dl, cand["model"], prompt, wt, cell_dir / "raw.json", timeout_s,
            f"review-{task['id']}-{cand['id']}", nudge_review=True,
        )
        (cell_dir / "review.md").write_text(text)
        verdict, gap = dl.last_verdict(text), dl.coverage_gap(text)
        meta = {
            "phase": "review", "task_id": task["id"], "repo": task["repo_path"].name,
            "stack": task.get("stack", "?"), "candidate_id": cand["id"], "model": cand["model"],
            "status": "OK", "applied_cleanly": True, "diff_bytes": len(diff_text.encode()),
            "verdict": verdict, "coverage": "partial" if gap else "full",
            "format_ok": verdict is not None and gap != "нет строки COVERAGE в ответе ревьюера",
            "format_nudged": bool(m.get("format_nudged")),
            "findings": count_findings(text),
            "wall_s": m["wall_s"], "tokens": m["tokens"], "cost_usd": m["cost_usd"],
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
    except Exception as e:
        meta = {
            "phase": "review", "task_id": task["id"], "repo": task["repo_path"].name,
            "stack": task.get("stack", "?"), "candidate_id": cand["id"], "model": cand["model"],
            "status": "ERROR", "error": str(e)[:400], "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
    (cell_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2))
    return meta


def blind_order(candidate_ids, salt, phase, task_id):
    """Детерминированное анонимное перемешивание кандидатов -> [(label, candidate_id), ...]."""
    keyed = sorted(
        candidate_ids,
        key=lambda cid: hashlib.sha256(f"{salt}:{phase}:{task_id}:{cid}".encode()).hexdigest(),
    )
    return [(LABELS[i], cid) for i, cid in enumerate(keyed)]


def parse_kv_line(text, key, valid_labels):
    """Парсит строку вида `KEY: A=8, B=6, C=9` (терпимо к markdown-разметке) -> {'A': 8, ...}."""
    matches = re.findall(rf"^[\s#>*_`\-\[]*{re.escape(key)}[\s*`_\]]*:\s*(.+)$", text, re.M | re.I)
    if not matches:
        return {}
    out = {}
    for lab, val in re.findall(r"\b([A-Z])\s*=\s*(\d+(?:\.\d+)?)", matches[-1]):
        if lab in valid_labels:
            out[lab] = float(val) if "." in val else int(val)
    return out


def parse_ranking(text, valid_labels):
    """Парсит строго ведущую цепочку `RANKING: B > A = C > D` (отсекая хвостовые комментарии)."""
    matches = re.findall(r"^[\s#>*_`\-\[]*RANKING[\s*`_\]]*:\s*(.+)$", text, re.M | re.I)
    if not matches:
        return []
    line = matches[-1].strip(" \t*`_")
    chain_m = re.match(r"([A-Z](?:\s*[>=]\s*[A-Z])*)", line)
    if not chain_m:
        return []
    groups, seen = [], set()
    for part in chain_m.group(1).split(">"):
        grp = []
        for tok in re.findall(r"[A-Z]", part):
            if tok in valid_labels and tok not in seen:
                grp.append(tok)
                seen.add(tok)
        if grp:
            groups.append(grp)
    return groups


def ranking_to_positions(groups):
    """Переводит группы ранжирования [['B'], ['A', 'C'], ['D']] в ранги {'B': 1.0, 'A': 2.5, 'C': 2.5, 'D': 4.0}."""
    pos, idx = {}, 1
    for grp in groups:
        avg = (idx + (idx + len(grp) - 1)) / 2.0
        for item in grp:
            pos[item] = avg
        idx += len(grp)
    return pos


def parse_judge_output(text, label_to_cid, phase):
    valid = set(label_to_cid.keys())
    scores_raw = parse_kv_line(text, "SCORES", valid)
    groups_raw = parse_ranking(text, valid)
    w_lines = re.findall(r"^[\s#>*_`\-\[]*WINNER[\s*`_\]]*:\s*(.+)$", text, re.M | re.I)
    c_matches = re.findall(r"^[\s#>*_`\-\[]*CONFIDENCE[\s*`_\]]*:\s*[\s*`_]*(high|medium|low)\b", text, re.M | re.I)

    groups = [[label_to_cid[lab] for lab in grp] for grp in groups_raw]
    positions = ranking_to_positions(groups)
    winner = None
    if w_lines:
        val = w_lines[-1].strip(" \t*`_")
        if re.match(r"^TIE\b", val, re.I):
            winner = "tie"
        else:
            lead = re.match(r"^([A-Z](?:\s*(?:=|/|and|,)\s*[A-Z])*)", val)
            labs = [x for x in re.findall(r"\b([A-Z])\b", lead.group(1)) if x in label_to_cid] if lead else []
            unique_labs = list(dict.fromkeys(labs))
            if len(unique_labs) > 1:
                winner = "tie"
            elif len(unique_labs) == 1:
                winner = label_to_cid[unique_labs[0]]
    if winner is None and groups:
        winner = groups[0][0] if len(groups[0]) == 1 else "tie"

    parsed = {
        "winner": winner,
        "confidence": c_matches[-1].lower() if c_matches else None,
        "ranking": groups,
        "ranks": positions,
        "scores": {label_to_cid[k]: v for k, v in scores_raw.items()},
    }
    if phase == "impl":
        parsed["issues"] = {label_to_cid[k]: v for k, v in parse_kv_line(text, "ISSUES", valid).items()}
    else:
        for field in ("REAL_MAJOR", "REAL_MINOR", "FALSE"):
            parsed[field.lower()] = {label_to_cid[k]: v for k, v in parse_kv_line(text, field, valid).items()}
    return parsed


def build_impl_judge_prompt(task, cand_metas, cell_root, suite):
    """Собирает единый слепой N-way промпт для сравнения всех валидных diff по задаче."""
    cap = int(suite["judge"].get("max_diff_chars_impl", 45000))
    eligible, excluded = [], []
    for cid, meta in cand_metas.items():
        patch_file = cell_root / cid / "final.patch"
        patch = patch_file.read_text() if patch_file.exists() else ""
        if meta.get("status") in FAILED_STATUSES and not patch.strip():
            excluded.append((cid, meta.get("status")))
        elif not patch.strip():
            excluded.append((cid, "EMPTY_DIFF"))
        else:
            eligible.append((cid, meta, patch))

    if len(eligible) < 2:
        return None, {}, excluded, "меньше двух непустых diff"
    if len({p for _, _, p in eligible}) == 1:
        return None, {cid: cid for cid, _, _ in eligible}, excluded, "все diff идентичны"

    ordered = blind_order([cid for cid, _, _ in eligible], suite["salt"], "impl", task["id"])
    by_cid = {cid: (meta, patch) for cid, meta, patch in eligible}
    label_to_cid = dict(ordered)
    blocks = []
    for lab, cid in ordered:
        meta, patch = by_cid[cid]
        truncated = f"\n[... обрезано до {cap} из {len(patch)} симв. ...]\n" if len(patch) > cap else ""
        blocks.append(
            f"=== КАНДИДАТ {lab} (checks_rc={meta.get('checks_rc')}, status={meta.get('status')}, "
            f"diff={len(patch) // 1024} КБ) ===\n{patch[:cap]}{truncated}"
        )
    labs = [lab for lab, _ in ordered]
    prompt = IMPL_JUDGE_PROMPT.format(
        labels=", ".join(labs), task=task["task_text"][:10000],
        candidates_block="\n\n".join(blocks),
        scores_fmt=", ".join(f"{l}=<1-10>" for l in labs),
        issues_fmt=", ".join(f"{l}=<число>" for l in labs),
    )
    return prompt, label_to_cid, excluded, None


def build_review_judge_prompt(task, cand_metas, cell_root, suite):
    """Собирает единый слепой N-way промпт для проверки и сравнения всех ревью по задаче."""
    diff_cap = int(suite["judge"].get("max_diff_chars_review", 90000))
    rev_cap = int(suite["judge"].get("max_review_chars", 30000))
    eligible, excluded = [], []
    for cid, meta in cand_metas.items():
        rev_file = cell_root / cid / "review.md"
        rev = rev_file.read_text() if rev_file.exists() else ""
        if meta.get("status") != "OK" or not rev.strip():
            excluded.append((cid, meta.get("status") or "MISSING"))
        else:
            eligible.append((cid, meta, rev))
    if len(eligible) < 2:
        return None, {}, excluded, "меньше двух готовых ревью"

    ordered = blind_order([cid for cid, _, _ in eligible], suite["salt"], "review", task["id"])
    by_cid = {cid: (meta, rev) for cid, meta, rev in eligible}
    label_to_cid = dict(ordered)
    blocks = []
    for lab, cid in ordered:
        _, rev = by_cid[cid]
        truncated = f"\n[... обрезано до {rev_cap} из {len(rev)} симв. ...]\n" if len(rev) > rev_cap else ""
        blocks.append(f"=== РЕВЬЮ {lab} ===\n{rev[:rev_cap]}{truncated}")
    diff_text = task["diff0_path"].read_text()
    diff_trunc = f"\n[... обрезано до {diff_cap} из {len(diff_text)} симв. ...]\n" if len(diff_text) > diff_cap else ""
    labs = [lab for lab, _ in ordered]
    prompt = REVIEW_JUDGE_PROMPT.format(
        labels=", ".join(labs), task=task["task_text"][:10000],
        diff=diff_text[:diff_cap] + diff_trunc,
        candidates_block="\n\n".join(blocks),
        counts_fmt=", ".join(f"{l}=<число>" for l in labs),
        scores_fmt=", ".join(f"{l}=<1-10>" for l in labs),
    )
    return prompt, label_to_cid, excluded, None


def compute_pairwise(judge_records, cand_ids):
    """Считает матрицу побед/поражений/ничьих для каждой пары кандидатов по RANKING судьи."""
    wins = {a: {b: [0, 0, 0] for b in cand_ids if b != a} for a in cand_ids}
    for rec in judge_records:
        ranks = rec.get("ranks") or {}
        for i, a in enumerate(cand_ids):
            if a not in ranks:
                continue
            for b in cand_ids[i + 1:]:
                if b not in ranks:
                    continue
                if ranks[a] < ranks[b]:
                    wins[a][b][0] += 1
                    wins[b][a][1] += 1
                elif ranks[a] > ranks[b]:
                    wins[a][b][1] += 1
                    wins[b][a][0] += 1
                else:
                    wins[a][b][2] += 1
                    wins[b][a][2] += 1
    return wins


def load_phase_data(suite, out_dir, phase):
    cands = [c["id"] for c in (suite[phase].get("candidates") or [])]
    tasks = [t for t in suite["tasks"] if phase in t["phases"]]
    cells, judges = {}, {}
    for t in tasks:
        tid = t["id"]
        cells[tid] = {}
        for cid in cands:
            mf = out_dir / phase / tid / cid / "meta.json"
            if mf.exists():
                cells[tid][cid] = json.loads(mf.read_text())
        jf = out_dir / phase / tid / "judge.json"
        if jf.exists():
            judges[tid] = json.loads(jf.read_text())
    return tasks, cands, cells, judges


def build_report(suite, out_dir):
    """Генерирует сводный report.md и summary.json по обеим фазам (impl и review)."""
    lines = [f"# A/B-матрица: `{suite['name']}`", ""]
    summary = {"name": suite["name"], "phases": {}}

    for phase in VALID_PHASES:
        tasks, cands, cells, judges = load_phase_data(suite, out_dir, phase)
        if not tasks or not cands:
            continue
        phase_title = "Исполнитель (`impl`)" if phase == "impl" else "Ревьюер (`review`)"
        lines += [f"## {phase_title}", ""]
        if phase == "impl":
            ic = suite["impl"]
            if ic.get("review_transport") == "dual" and ic.get("review_models"):
                rev_desc = "dual(" + " || ".join(ic["review_models"]) + ")"
            else:
                rev_desc = f"{ic.get('review_transport', 'config')}:{ic.get('review_model', '')}"
            lines.append(f"Задач: {len(tasks)}, кандидатов: {len(cands)}, фиксированный ревьюер: `{rev_desc}`, раундов: {ic.get('rounds', 2)}.")
        else:
            lines.append(f"Задач: {len(tasks)}, кандидатов: {len(cands)}. Дерево: `parent + diff-0.patch`.")
        lines.append("")

        agg = {}
        for cid in cands:
            rows = [cells[t["id"]][cid] for t in tasks if cid in cells[t["id"]]]
            ok_rows = [r for r in rows if r.get("status") not in FAILED_STATUSES]
            toks = zero_tokens()
            for r in ok_rows:
                add_tokens(toks, r.get("tokens") or {})
            walls = [r["wall_s"] for r in ok_rows if r.get("wall_s") is not None]
            entry = {
                "done": len(rows), "ok": len(ok_rows), "failed": len(rows) - len(ok_rows),
                "med_wall_s": round(statistics.median(walls), 1) if walls else 0.0,
                "sum_wall_s": round(sum(walls), 1) if walls else 0.0,
                "tokens": toks, "judge_wins": 0, "judge_scores": [], "judge_ranks": [],
            }
            if phase == "impl":
                entry["pass"] = sum(1 for r in ok_rows if r.get("status") == "PASS")
                entry["green_first"] = sum(
                    1 for r in ok_rows
                    if r.get("first_checks_rc", r.get("checks_rc")) == 0
                    and (r.get("first_check_fixes", r.get("check_fixes")) or 0) == 0
                )
                entry["rounds_sum"] = sum(r.get("rounds") or 0 for r in ok_rows)
                entry["fixes_sum"] = sum(r.get("check_fixes") or 0 for r in ok_rows)
                impl_times = [r["impl_s"] for r in ok_rows if r.get("impl_s") is not None]
                entry["med_impl_s"] = round(statistics.median(impl_times), 1) if impl_times else 0.0
                entry["findings"] = {s: sum((r.get("findings") or {}).get(s, 0) for r in ok_rows) for s in SEVERITIES}
                entry["issues_sum"] = 0
            else:
                entry["format_ok"] = sum(1 for r in ok_rows if r.get("format_ok"))
                entry["changes_req"] = sum(1 for r in ok_rows if r.get("verdict") == "CHANGES_REQUESTED")
                entry["approve"] = sum(1 for r in ok_rows if r.get("verdict") == "APPROVE")
                entry["findings"] = {s: sum((r.get("findings") or {}).get(s, 0) for r in ok_rows) for s in SEVERITIES}
                entry["real_major"], entry["real_minor"], entry["false_pos"] = 0, 0, 0
            agg[cid] = entry

        judge_toks, judge_cost, judge_calls = zero_tokens(), 0.0, 0
        for jrec in judges.values():
            if jrec.get("judge_model"):
                judge_calls += 1
            add_tokens(judge_toks, jrec.get("judge_tokens") or {})
            judge_cost += float(jrec.get("judge_cost_usd") or 0.0)
            w = jrec.get("winner")
            if w in agg:
                agg[w]["judge_wins"] += 1
            for cid, sc in (jrec.get("scores") or {}).items():
                if cid in agg:
                    agg[cid]["judge_scores"].append(sc)
            for cid, rk in (jrec.get("ranks") or {}).items():
                if cid in agg:
                    agg[cid]["judge_ranks"].append(rk)
            if phase == "impl":
                for cid, iss in (jrec.get("issues") or {}).items():
                    if cid in agg:
                        agg[cid]["issues_sum"] += int(iss)
            else:
                for key, dst in (("real_major", "real_major"), ("real_minor", "real_minor"), ("false", "false_pos")):
                    for cid, v in (jrec.get(key) or {}).items():
                        if cid in agg:
                            agg[cid][dst] += int(v)

        if phase == "impl":
            lines += [
                "| Кандидат | Готово | PASS | Зелёные с 1-го | Раунды / фиксы | Находки 1-го ревью (B/M/m/n) | Мед. ход / стена, с | Токены (in/out/think) | Судья: победы / ср.балл / ср.ранг / issues |",
                "|---|---:|---:|---:|---:|---|---:|---|---|",
            ]
            for cid in cands:
                e, t = agg[cid], agg[cid]["tokens"]
                sc = f"{statistics.mean(e['judge_scores']):.1f}" if e["judge_scores"] else "—"
                rk = f"{statistics.mean(e['judge_ranks']):.2f}" if e["judge_ranks"] else "—"
                jtxt = f"{e['judge_wins']} / {sc} / {rk} / {e['issues_sum']}" if judges else "*(не запускался)*"
                fail_note = f" ({e['failed']} сбой)" if e["failed"] else ""
                lines.append(
                    f"| `{cid}` | {e['done']}/{len(tasks)}{fail_note} | {e['pass']}/{e['ok']} | {e['green_first']}/{e['ok']} | "
                    f"{e['rounds_sum']} / {e['fixes_sum']} | {fmt_findings(e['findings'])} | "
                    f"{e['med_impl_s']:.0f} / {e['med_wall_s']:.0f} | "
                    f"{fmt_k(t['input'])}/{fmt_k(t['output'])}/{fmt_k(t['reasoning'])} | {jtxt} |"
                )
        else:
            lines += [
                "| Кандидат | Готово | Формат OK | CR / APPR | Находки (B/M/m/n) | Мед. время, с | Токены (in/out/think) | Судья: победы / ср.балл / ср.ранг | Реал. M/m / Ложные |",
                "|---|---:|---:|---:|---|---:|---|---|---|",
            ]
            for cid in cands:
                e, t = agg[cid], agg[cid]["tokens"]
                sc = f"{statistics.mean(e['judge_scores']):.1f}" if e["judge_scores"] else "—"
                rk = f"{statistics.mean(e['judge_ranks']):.2f}" if e["judge_ranks"] else "—"
                jtxt = f"{e['judge_wins']} / {sc} / {rk}" if judges else "*(не запускался)*"
                rf = f"{e['real_major']}/{e['real_minor']} / {e['false_pos']}" if judges else "—"
                fail_note = f" ({e['failed']} сбой)" if e["failed"] else ""
                lines.append(
                    f"| `{cid}` | {e['done']}/{len(tasks)}{fail_note} | {e['format_ok']}/{e['ok']} | "
                    f"{e['changes_req']} / {e['approve']} | {fmt_findings(e['findings'])} | "
                    f"{e['med_wall_s']:.0f} | {fmt_k(t['input'])}/{fmt_k(t['output'])}/{fmt_k(t['reasoning'])} | "
                    f"{jtxt} | {rf} |"
                )

        lines += ["", f"### Детализация по задачам ({phase})", ""]
        lines.append(f"| Задача | Стек | " + " | ".join(f"`{c}`" for c in cands) + " | Судья (ranking) |")
        lines.append("|---|---|" + "---|" * len(cands) + "---|")
        for t in tasks:
            tid, cols = t["id"], []
            for cid in cands:
                r = cells[tid].get(cid)
                if not r:
                    cols.append("—")
                elif r.get("status") in FAILED_STATUSES:
                    cols.append(r.get("status") or "ERR")
                elif phase == "impl":
                    cols.append(f"{r['status']} R{r.get('rounds', 0)} {r.get('impl_s', 0):.0f}s")
                else:
                    vshort = "CR" if r.get("verdict") == "CHANGES_REQUESTED" else ("AP" if r.get("verdict") == "APPROVE" else "?")
                    cols.append(f"{vshort} {fmt_findings(r.get('findings'))} {r.get('wall_s', 0):.0f}s")
            j = judges.get(tid)
            if j and j.get("ranking"):
                jcol = " > ".join("=".join(g) for g in j["ranking"])
                if j.get("confidence"):
                    jcol += f" ({j['confidence']})"
            elif j and j.get("note"):
                jcol = j["note"]
            else:
                jcol = "—"
            lines.append(f"| `{tid}` | {t.get('stack', '?')} | " + " | ".join(cols) + f" | {jcol} |")

        if judges:
            pw = compute_pairwise(list(judges.values()), cands)
            lines += ["", f"### Попарная матрица побед судьи ({phase}, W-L-T строки против столбца)", ""]
            lines.append("| Модель | " + " | ".join(f"`{c}`" for c in cands) + " |")
            lines.append("|---|" + "---|" * len(cands))
            for a in cands:
                row_vals = ["—" if a == b else f"{pw[a][b][0]}-{pw[a][b][1]}-{pw[a][b][2]}" for b in cands]
                lines.append(f"| `{a}` | " + " | ".join(row_vals) + " |")
            lines += [
                "",
                f"Расход судьи ({phase}): вызовов {judge_calls}, "
                f"токены in={fmt_k(judge_toks['input'])} / out={fmt_k(judge_toks['output'])} / "
                f"think={fmt_k(judge_toks['reasoning'])} / cache={fmt_k(judge_toks['cache_read'])}"
                + (f", ${judge_cost:.3f}" if judge_cost else "") + ".",
            ]

        lines.append("")
        summary["phases"][phase] = {
            "tasks": len(tasks), "candidates": agg, "judged": len(judges),
            "judge_calls": judge_calls, "judge_tokens": judge_toks,
        }

    (out_dir / "report.md").write_text("\n".join(lines) + "\n")
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    return out_dir / "report.md"


def cmd_validate(args):
    suite = load_manifest(args.manifest)
    resolved = [resolve_task(t, verify_diff0=True) for t in suite["tasks"]]
    jmodel = suite["judge"].get("model", "agy:claude-sonnet-5-5-high")
    print(f"Suite: {suite['name']} ({len(resolved)} задач)")
    print(f"  impl   кандидаты ({len(suite['impl'].get('candidates') or [])}): "
          + ", ".join(f"{c['id']}={c['model']}" for c in (suite['impl'].get('candidates') or [])))
    print(f"  review кандидаты ({len(suite['review'].get('candidates') or [])}): "
          + ", ".join(f"{c['id']}={c['model']}" for c in (suite['review'].get('candidates') or [])))
    print(f"  judge  модель: {jmodel}")
    print()
    n_impl, n_rev, warn_missing, bad_diff0 = 0, 0, 0, 0
    for i, t in enumerate(resolved, 1):
        n_impl += int("impl" in t["phases"])
        n_rev += int("review" in t["phases"])
        o = t["orig"]
        chk_s = int((o.get("timings") or {}).get("checks") or 0)
        warns = []
        if t["missing_refs"]:
            warn_missing += 1
            warns.append(f"missing_ext={len(t['missing_refs'])}")
        if "review" in t["phases"] and not t["diff0_ok"]:
            bad_diff0 += 1
            warns.append("diff0_apply=FAIL")
        wtag = f" WARN:{','.join(warns)}" if warns else ""
        print(
            f"  {i:2d}. {t['id']:18s} [{t.get('stack','?'):9s}] {t['repo_path'].name:20s} "
            f"phases={','.join(t['phases']):11s} {t['diff0_kb']:3d}KB R{o.get('rounds',0)} "
            f"find={fmt_findings(t['orig_findings']):7s} chk={chk_s:3d}s{wtag} | {t['title'][:55]}"
        )
    ic = len(suite["impl"].get("candidates") or [])
    rc = len(suite["review"].get("candidates") or [])
    print()
    print(f"Итого запусков сбора данных: impl={n_impl}×{ic}={n_impl * ic}, review={n_rev}×{rc}={n_rev * rc} (всего {n_impl * ic + n_rev * rc}).")
    print(f"Итого вызовов судьи ({jmodel}, 1 N-way вызов на задачу): impl={n_impl}, review={n_rev} (всего {n_impl + n_rev}).")
    if bad_diff0:
        print(f"ОШИБКА: у {bad_diff0} review-задач diff-0.patch не применяется к parent!")
        return 1
    if warn_missing:
        print(f"ВНИМАНИЕ: у {warn_missing} задач есть отсутствующие внешние ссылки в task.md!")
        return 1 if args.strict else 0
    return 0


def cmd_run(args):
    suite = load_manifest(args.manifest)
    out_dir = expand(args.out) if args.out else expand("~/.local/state/llm-loop-ab") / f"{suite['name']}-{time.strftime('%Y%m%d-%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)
    snap_manifest = out_dir / "suite.toml"
    if Path(args.manifest).resolve() != snap_manifest.resolve():
        shutil.copy2(args.manifest, snap_manifest)

    dl = load_dl()
    resolved = [resolve_task(t) for t in suite["tasks"]]
    only_tasks = set(args.tasks.split(",")) if args.tasks else None
    only_models = set(args.models.split(",")) if args.models else None
    phases = list(VALID_PHASES) if args.phase == "all" else [args.phase]
    warmed_repos = set()

    for phase in phases:
        cands = suite[phase].get("candidates") or []
        if only_models:
            cands = [c for c in cands if c["id"] in only_models]
        tasks = [t for t in resolved if phase in t["phases"] and (not only_tasks or t["id"] in only_tasks)]
        if not tasks or not cands:
            continue
        log(f"=== Фаза {phase}: {len(tasks)} задач × {len(cands)} кандидатов (вывод: {out_dir}) ===")
        bad_streak = 0
        # Задачи идут в порядке манифеста (прогрев выполняется один раз на репозиторий)
        for t in tasks:
            repo = t["repo_path"]
            rcfg = suite["repos"].get(str(repo), {})
            wt = worktree_path(suite["worktree_root"], repo)
            ensure_worktree(repo, wt, t["parent"], rcfg)

            if phase == "impl" and str(repo) not in warmed_repos:
                warmed_repos.add(str(repo))
                warmup = rcfg.get("warmup_cmd")
                if warmup:
                    wenv = clean_child_env(wt)
                    if is_rust_repo(repo, rcfg):
                        target = suite["cargo_target_root"] / repo_slug(repo)
                        target.mkdir(parents=True, exist_ok=True)
                        wenv.update(
                            CARGO_TARGET_DIR=str(target),
                            CARGO_PROFILE_DEV_DEBUG="line-tables-only",
                            CARGO_INCREMENTAL="0",
                        )
                    w_timeout = int(rcfg.get("warmup_timeout_s", 1800))
                    log(f"  прогрев {repo.name}: {warmup}")
                    try:
                        w = run_grouped(warmup, cwd=wt, env=wenv, timeout_s=w_timeout, shell=True)
                        log(f"  прогрев {repo.name}: rc={w.returncode}"
                            + (f" ({w.stderr.strip()[-180:]})" if w.returncode != 0 and w.stderr.strip() else ""))
                    except subprocess.TimeoutExpired:
                        log(f"  прогрев {repo.name}: таймаут {w_timeout} с (продолжаю)")

            for cand in cands:
                cell_dir = out_dir / phase / t["id"] / cand["id"]
                mf = cell_dir / "meta.json"
                if mf.exists():
                    prev = json.loads(mf.read_text())
                    if prev.get("status") not in FAILED_STATUSES or not args.retry_errors:
                        log(f"  [{phase}] {t['id']}/{cand['id']}: уже готово ({prev.get('status')}), пропускаю")
                        continue
                if free_gb(wt) < suite["min_free_gb"]:
                    log(f"свободно меньше {suite['min_free_gb']} ГБ — останавливаюсь")
                    build_report(suite, out_dir)
                    return 2

                log(f"  [{phase}] старт {t['id']} / {cand['id']} ({cand['model']})")
                if phase == "impl":
                    meta = run_impl_cell(t, cand, suite, wt, rcfg, cell_dir, out_dir)
                    log(f"  [{phase}] готово {t['id']}/{cand['id']}: {meta.get('status')} "
                        f"R{meta.get('rounds', 0)} impl={meta.get('impl_s', 0)}s wall={meta.get('wall_s', 0)}s")
                    failed = meta.get("status") in FAILED_STATUSES
                else:
                    meta = run_review_cell(dl, t, cand, suite, wt, cell_dir)
                    log(f"  [{phase}] готово {t['id']}/{cand['id']}: {meta.get('status')} "
                        f"verdict={meta.get('verdict')} find={fmt_findings(meta.get('findings'))} wall={meta.get('wall_s', 0)}s")
                    failed = meta.get("status") != "OK"

                build_report(suite, out_dir)
                bad_streak = bad_streak + 1 if failed else 0
                if bad_streak >= 3:
                    log(f"три сбоя подряд в фазе {phase} — останавливаюсь, смотрите логи в {out_dir}")
                    return 2
            reset_worktree(wt, t["parent"])

    rep = build_report(suite, out_dir)
    log(f"Сбор данных завершён. Отчёт: {rep}")
    return 0


def cmd_judge(args):
    suite = load_manifest(args.manifest)
    out_dir = expand(args.out)
    if not out_dir.exists():
        sys.exit(f"каталог результатов не найден: {out_dir}")
    judge_model = args.judge_model or suite["judge"].get("model") or "agy:claude-sonnet-5-5-high"
    parse_model_spec(judge_model)
    timeout_s = int(args.timeout or suite["judge"].get("timeout_s") or 1200)
    only_tasks = set(args.tasks.split(",")) if args.tasks else None
    phases = list(VALID_PHASES) if args.phase == "all" else [args.phase]
    resolved = {t["id"]: resolve_task(t) for t in suite["tasks"]}
    dl = load_dl()

    planned = []
    for phase in phases:
        tasks, cands, cells, judges = load_phase_data(suite, out_dir, phase)
        for t in tasks:
            tid = t["id"]
            if only_tasks and tid not in only_tasks:
                continue
            if tid in judges and not args.force:
                log(f"  [judge:{phase}] {tid}: уже оценено (winner={judges[tid].get('winner')}), пропускаю")
                continue
            cand_metas = {cid: cells[tid][cid] for cid in cands if cid in cells[tid]}
            cell_root = out_dir / phase / tid
            if phase == "impl":
                prompt, lmap, excluded, skip_reason = build_impl_judge_prompt(resolved[tid], cand_metas, cell_root, suite)
            else:
                prompt, lmap, excluded, skip_reason = build_review_judge_prompt(resolved[tid], cand_metas, cell_root, suite)
            planned.append((phase, resolved[tid], prompt, lmap, excluded, skip_reason))

    total_chars = sum(len(p) for _, _, p, _, _, _ in planned if p)
    callable_items = [x for x in planned if x[2]]
    log(f"Судья `{judge_model}`: вызовов={len(callable_items)} (из {len(planned)} задач), "
        f"суммарный объём промптов≈{total_chars // 1024} КБ (~{total_chars // 4:,} input-токенов без чтения файлов)")
    for phase, t, prompt, lmap, excluded, skip_reason in planned:
        if skip_reason:
            print(f"  [SKIP] {phase:6s} {t['id']:18s}: {skip_reason} (excluded={excluded})")
        else:
            print(f"  [CALL] {phase:6s} {t['id']:18s}: {len(lmap)} канд., prompt={len(prompt) // 1024:3d} КБ"
                  + (f", excluded={excluded}" if excluded else ""))
    if args.dry_run:
        return 0

    for phase, t, prompt, lmap, excluded, skip_reason in planned:
        jdir = out_dir / phase / t["id"]
        if skip_reason:
            if "идентичны" in skip_reason:
                jdir.mkdir(parents=True, exist_ok=True)
                ranking = [list(lmap.keys())]
                if excluded:
                    ranking.append([cid for cid, _ in excluded])
                rec = {
                    "phase": phase, "task_id": t["id"], "winner": "tie", "note": skip_reason,
                    "excluded": excluded, "ranking": ranking, "ranks": ranking_to_positions(ranking), "scores": {},
                }
                (jdir / "judge.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2))
                build_report(suite, out_dir)
            # При «меньше двух...» judge.json не пишем, чтобы после дозапуска кандидатов задача оценилась без --force.
            continue

        repo = t["repo_path"]
        rcfg = suite["repos"].get(str(repo), {})
        wt = worktree_path(suite["worktree_root"], repo)
        ensure_worktree(repo, wt, t["parent"], rcfg)
        jdir.mkdir(parents=True, exist_ok=True)
        try:
            if phase == "review":
                apply_diff0(wt, t["parent"], t["diff0_path"])
            (jdir / "judge-prompt.md").write_text(prompt)
            log(f"  [judge:{phase}] {t['id']} ({len(lmap)} канд., {len(prompt) // 1024} КБ) -> {judge_model}")
            text, m = run_readonly_model(
                dl, judge_model, prompt, wt, jdir / "judge.raw.json", timeout_s, f"judge-{phase}-{t['id']}"
            )
            (jdir / "judge.md").write_text(text)
            parsed = parse_judge_output(text, lmap, phase)
            if not parsed["ranking"]:
                log(f"  [judge:{phase}] {t['id']} ОШИБКА формата: нет строки RANKING (сырой ответ в judge.md)")
                continue
            if excluded:
                parsed["ranking"].append([cid for cid, _ in excluded])
                parsed["ranks"] = ranking_to_positions(parsed["ranking"])
            rec = {
                "phase": phase, "task_id": t["id"], "judge_model": judge_model,
                "blind_map": lmap, "excluded": excluded, "wall_s": m["wall_s"],
                "judge_tokens": m["tokens"], "judge_cost_usd": m["cost_usd"],
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **parsed,
            }
            (jdir / "judge.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2))
            log(f"  [judge:{phase}] {t['id']}: winner={rec['winner']} ({rec.get('confidence')}), "
                f"wall={m['wall_s']}s, tok={fmt_k(m['tokens']['input'])}/{fmt_k(m['tokens']['output'])}")
        except Exception as e:
            log(f"  [judge:{phase}] {t['id']} ОШИБКА: {e}")
        finally:
            reset_worktree(wt, t["parent"])
        build_report(suite, out_dir)

    rep = build_report(suite, out_dir)
    log(f"Судейство завершено. Отчёт: {rep}")
    return 0


def cmd_report(args):
    suite = load_manifest(args.manifest)
    out_dir = expand(args.out)
    print(build_report(suite, out_dir))
    return 0


def cmd_cleanup(args):
    suite = load_manifest(args.manifest)
    repos = sorted({t["repo_path"] for t in suite["tasks"]})
    for repo in repos:
        wt = worktree_path(suite["worktree_root"], repo)
        if wt.exists():
            log(f"удаляю worktree {wt}")
            sh("git", "worktree", "remove", "--force", str(wt), cwd=repo, check=False)
            if wt.exists():
                shutil.rmtree(wt, ignore_errors=True)
        if wt.parent.exists() and wt.parent != suite["worktree_root"] and not any(wt.parent.iterdir()):
            wt.parent.rmdir()
    if args.drop_cargo_cache and suite["cargo_target_root"].exists():
        log(f"удаляю {suite['cargo_target_root']}")
        shutil.rmtree(suite["cargo_target_root"], ignore_errors=True)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate", help="проверить манифест, коммиты, внешние ссылки и diff-0.patch")
    p_val.add_argument("manifest", help="путь к suite.toml")
    p_val.add_argument("--strict", action="store_true", help="возвращать код 1 при отсутствующих внешних ссылках")
    p_val.set_defaults(func=cmd_validate)

    p_run = sub.add_parser("run", help="собрать прогоны моделей (без вызова судьи)")
    p_run.add_argument("manifest", help="путь к suite.toml")
    p_run.add_argument("--out", help="каталог результатов (повторный запуск продолжает)")
    p_run.add_argument("--phase", choices=("impl", "review", "all"), default="all")
    p_run.add_argument("--tasks", help="подмножество task id через запятую")
    p_run.add_argument("--models", help="подмножество candidate id через запятую")
    p_run.add_argument("--retry-errors", action="store_true", help="переиграть ячейки со статусом ERROR/INFRA/SAFETY")
    p_run.set_defaults(func=cmd_run)

    p_j = sub.add_parser("judge", help="отложенное слепое N-way судейство поверх собранных данных")
    p_j.add_argument("manifest", help="путь к suite.toml")
    p_j.add_argument("--out", required=True, help="каталог результатов из фазы run")
    p_j.add_argument("--phase", choices=("impl", "review", "all"), default="all")
    p_j.add_argument("--judge-model", help="переопределить модель судьи (например agy:claude-sonnet-5-5-high)")
    p_j.add_argument("--tasks", help="подмножество task id через запятую")
    p_j.add_argument("--timeout", type=int, help="таймаут одного вызова судьи, с")
    p_j.add_argument("--force", action="store_true", help="переоценить уже оценённые задачи")
    p_j.add_argument("--dry-run", action="store_true", help="показать план и размер промптов без вызова модели")
    p_j.set_defaults(func=cmd_judge)

    p_rep = sub.add_parser("report", help="пересобрать report.md и summary.json")
    p_rep.add_argument("manifest", help="путь к suite.toml")
    p_rep.add_argument("--out", required=True)
    p_rep.set_defaults(func=cmd_report)

    p_cl = sub.add_parser("cleanup", help="удалить временные git worktree")
    p_cl.add_argument("manifest", help="путь к suite.toml")
    p_cl.add_argument("--drop-cargo-cache", action="store_true")
    p_cl.set_defaults(func=cmd_cleanup)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
