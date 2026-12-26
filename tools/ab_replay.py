#!/usr/bin/env python3
"""A/B исполнителей llm-loop: переиграть пункты уже сделанного эпика другой моделью в отдельном worktree.
Запускается из основного репозитория проекта; нужны `llm-loop` в PATH, `claude` (судья) и журнал исходных запусков.

Каждый пункт идёт с базы своего коммита (родитель коммита пункта), с тем же task.md, --scope и --unlock, что в
исходном запуске, — не цепочкой: задания следующих пунктов писались с учётом результата предыдущих у исходной модели.
Дальше для пары «исходный запуск / переигровка»: метрики из result.json и review-1.md и слепое парное сравнение
итоговых diff ревьюером Claude (A/B в случайном порядке).

    ab_replay.py --worktree ../proj-ab --from <коммит перед 1-м пунктом> --to <последний коммит эпика> \
                 --model провайдер/модель
    ab_replay.py --worktree ../proj-ab --runs <запуск>[,<запуск>…] --model ...   # пункты по именам первых запусков
                                     (если запуск продолжали через --continue, берётся коммит цепочки, а метрики —
                                      первого запуска: там были проблемы)
    ab_replay.py ... --list          только показать пункты
Для Rust-проектов (есть Cargo.toml) по умолчанию: свой CARGO_TARGET_DIR, debug = line-tables-only, прогрев
`cargo test --no-run`, удаление устаревших тестовых бинарников между пунктами (они по ~290 МБ на хеш и копятся);
для других — `--warmup-cmd`. Журнал переигровок отдельный (`LLM_LOOP_HOME`), чтобы не мешать журналу эпика.
Не меняйте во время работы bin/ и skills/ llm-loop-coder, .git/config основного репозитория (кроме веток) и конфиги
opencode: это защищённые пути, и запуск остановится SAFETY. Выбор исполнителя — LLM_LOOP_IMPL_MODEL (скрипт ставит сам).
Повторный запуск продолжает: пункты, уже записанные в results.json, пропускаются.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

JUDGE_MODEL = "claude-sonnet-5-5"
SEVERITIES = ("blocker", "major", "minor", "nit")

JUDGE_PROMPT = """Два исполнителя независимо реализовали одно и то же задание в одном и том же репозитории (код перед тобой —
состояние ДО изменений). Ниже задание и два итоговых diff: A и B. Какой лучше? Кто их написал, неизвестно.

Оценивай по существу, а не по длине: соответствие заданию и критериям готовности, корректность и граничные случаи,
качество тестов (проверяют ли поведение, не подогнаны ли под код, не ослаблены ли), дисциплина области (не тронуто ли лишнее,
нет ли обходов запретов задания), простота и риск регрессий. Нужное для проверки читай в репозитории (Read/Grep/Glob).

=== ЗАДАНИЕ ===
{task}

=== DIFF A ===
{a}

=== DIFF B ===
{b}

=== ОТВЕТ ===
Коротко (до 12 строк): главные различия и что в каждом хуже. Последними тремя строками, в точности в таком виде:
WINNER: A|B|TIE
CONFIDENCE: high|medium|low
ISSUES: A=<число существенных проблем>, B=<число существенных проблем>
"""


def sh(*cmd, cwd=None, check=True, env=None, input=None, timeout=None):
    return subprocess.run(cmd, cwd=cwd, check=check, capture_output=True, text=True, env=env, input=input,
                          timeout=timeout)


def log(msg):
    print(f"[ab {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def journal_of(repo, env):
    return Path(sh("llm-loop", "home", cwd=repo, env=env).stdout.strip())


def iter_journal_run_dirs(journal):
    """Обходит не-симлинковые каталоги запусков RUNS/* и RUNS/wt/*/* с обычным result.json."""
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


def resolve_journal_run(journal, name):
    """Разрешает имя запуска, путь или короткое имя слота <name> в RUNS/* или RUNS/wt/*/* без симлинков."""
    raw = name.strip()
    j = Path(journal)
    if not raw:
        sys.exit(f"пустое имя запуска в {journal}")
    p = Path(raw)
    if p.is_absolute() or "/" in raw or "\\" in raw:
        cand = p if (p.is_absolute() or p.exists() or p.is_symlink()) else (j / p)
        if cand != p:
            cur = j
            for part in p.parts:
                cur = cur / part
                if cur.is_symlink():
                    sys.exit(f"запуск {raw!r} содержит симлинк")
        elif not p.is_absolute():
            cur = Path()
            for part in p.parts:
                cur = cur / part
                if cur.is_symlink():
                    sys.exit(f"запуск {raw!r} содержит симлинк")
        res = cand / "result.json"
        if cand.is_symlink() or not cand.is_dir() or res.is_symlink() or not res.is_file():
            sys.exit(f"запуск {raw!r} не найден в {journal}")
        return cand
    matches = [d for d in iter_journal_run_dirs(j) if d.name == raw]
    if len(matches) > 1:
        sys.exit(f"неоднозначное имя запуска {raw!r}: {', '.join(str(m) for m in matches)}")
    if len(matches) == 1:
        return matches[0]
    if raw not in (".", "..", "wt"):
        wt_root = j / "wt"
        slot_dir = wt_root / raw
        if (wt_root.is_dir() and not wt_root.is_symlink()
                and slot_dir.is_dir() and not slot_dir.is_symlink()):
            slot_runs = [
                d for d in slot_dir.iterdir()
                if not d.is_symlink() and d.is_dir()
                and (d / "result.json").is_file() and not (d / "result.json").is_symlink()
            ]
            if slot_runs:
                slot_runs.sort(key=lambda d: (d.name, str(d)))
                return slot_runs[-1]
    sys.exit(f"запуск {raw!r} не найден в {journal}")


def load_items(repo, journal, first, last):
    by = {}
    by_parent_name = {}
    for run_dir in iter_journal_run_dirs(journal):
        try:
            r = json.loads((run_dir / "result.json").read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(r, dict):
            continue
        by_parent_name[(run_dir.parent.resolve(), run_dir.name)] = (run_dir, r)
        if r.get("commit") and not r.get("review_only"):
            by[r["commit"][:8]] = (run_dir, r)
    items = []
    for c in sh("git", "rev-list", "--reverse", f"{first}..{last}", cwd=repo).stdout.split():
        if c[:8] not in by:
            log(f"коммит {c[:8]} без запуска в журнале — пропускаю")
            continue
        last_dir, last_r = by[c[:8]]
        orig_dir, orig_r = last_dir, last_r
        visited = {orig_dir.resolve()}
        while orig_r.get("continued_from"):
            prev_name = Path(str(orig_r["continued_from"])).name
            prev = by_parent_name.get((orig_dir.parent.resolve(), prev_name))
            if not prev or prev[0].resolve() in visited:
                break
            orig_dir, orig_r = prev
            visited.add(orig_dir.resolve())
        commit_parent = sh("git", "rev-parse", f"{c}^", cwd=repo).stdout.strip()
        base = orig_r.get("head")
        if (isinstance(base, str) and base
                and sh("git", "rev-parse", "--verify", f"{base}^{{commit}}", cwd=repo, check=False).returncode == 0):
            parent = base
        else:
            parent = commit_parent
        item = {
            "commit": c, "parent": parent, "commit_parent": commit_parent,
            "run_dir": orig_dir, "orig": orig_r, "last": last_r,
            "title": sh("git", "log", "-1", "--format=%s", c, cwd=repo).stdout.strip()[:90],
        }
        if last_dir != orig_dir:
            item["chain_end"] = last_dir.name
        items.append(item)
    return items


def load_runs(repo, journal, names):
    """Пункты по именам первых запусков или коротким именам слотов. Если запуск остановился (OPEN/INFRA/SAFETY)
    и его продолжили через --continue, итоговый коммит — у запуска цепочки; метрики «исходного» берём у выбранного."""
    all_runs = []
    for d in iter_journal_run_dirs(journal):
        try:
            data = json.loads((d / "result.json").read_text())
            if isinstance(data, dict):
                all_runs.append((d.name, d, data))
        except (OSError, ValueError):
            pass
    items = []
    for raw in names:
        name = raw.strip()
        run_dir = resolve_journal_run(journal, name)
        r = json.loads((run_dir / "result.json").read_text())
        if not isinstance(r, dict):
            sys.exit(f"{name}: некорректный result.json")
        cur_name, cur_dir, last = run_dir.name, run_dir, r
        visited = {run_dir.resolve()}
        cur_parent = run_dir.parent.resolve()
        while not last.get("commit"):  # идём вперёд по --continue до коммита
            nxt = [
                (n, d, x) for n, d, x in all_runs
                if isinstance(x, dict)
                and x.get("continued_from") == cur_name
                and d.parent.resolve() == cur_parent
                and d.resolve() not in visited
            ]
            if not nxt:
                sys.exit(f"{name}: нет коммита в цепочке")
            cur_name, cur_dir, last = nxt[-1]
            visited.add(cur_dir.resolve())
        commit = last["commit"]
        commit_parent = sh("git", "rev-parse", f"{commit}^", cwd=repo).stdout.strip()
        base = r.get("head")
        if (isinstance(base, str) and base
                and sh("git", "rev-parse", "--verify", f"{base}^{{commit}}", cwd=repo, check=False).returncode == 0):
            parent = base
        else:
            parent = commit_parent
        if parent != commit_parent:
            log(f"{name}: родитель коммита {commit_parent[:8]} не совпадает с head запуска {parent[:8]} — беру head запуска")
        items.append({
            "commit": commit, "parent": parent, "commit_parent": commit_parent,
            "run_dir": run_dir, "orig": r, "last": last, "chain_end": cur_name,
            "title": sh("git", "log", "-1", "--format=%s", commit, cwd=repo).stdout.strip()[:90],
        })
    return items


def count_findings(review_md):
    """Находки первого ревью по severity: строки-заголовки вида `**F1 (major) …` / `### F1 · minor`."""
    out = dict.fromkeys(SEVERITIES, 0)
    if not review_md or not review_md.is_file():
        return None
    for line in review_md.read_text().splitlines():
        if re.match(r"[\s#>*_`\-\[]*F\d+\b", line):
            m = re.search(r"\b(blocker|major|minor|nit)\b", line, re.I)
            if m:
                out[m.group(1).lower()] += 1
    return out


def metrics(run_dir, r):
    v = (r.get("verdicts") or [{}])[0]
    return {"status": r["status"], "rounds": r.get("rounds"), "check_fixes": r.get("check_fixes"),
            "impl_s": (r.get("timings") or {}).get("impl"), "checks_s": (r.get("timings") or {}).get("checks"),
            "diff_kb": round((r.get("diff_bytes") or 0) / 1024), "first_verdict": v.get("verdict"),
            "first_coverage": v.get("coverage"), "findings": count_findings(Path(run_dir) / "review-1.md"),
            "cost_usd": r.get("cost_usd"), "run": Path(run_dir).name,
            "models": r.get("impl_models")}


def reset_to(wt, rev):
    sh("git", "checkout", "-q", "--detach", rev, cwd=wt)
    sh("git", "reset", "-q", "--hard", cwd=wt)
    sh("git", "clean", "-qfd", cwd=wt)  # без -x: ignored (target, .env) остаются


def drop_stale_test_binaries(target):
    """Тестовые бинарники по ~290 МБ на хеш: между пунктами исходники меняются, и старые варианты только копятся
    (на tasklerq target/debug/deps = 70 ГБ, из них 69 ГБ не открывались неделю). Исполняемые файлы удаляем —
    cargo пересоберёт их в любом случае; библиотеки зависимостей остаются."""
    deps = Path(target) / "debug" / "deps"
    freed = 0
    if deps.is_dir():
        for p in deps.iterdir():
            if p.is_file() and not p.suffix and os.access(p, os.X_OK) and p.stat().st_size > 10_000_000:
                freed += p.stat().st_size
                p.unlink()
    return freed / 1e9


def free_gb(path):
    return shutil.disk_usage(path).free / 1e9


def judge(wt, task, orig_patch, new_patch, seed):
    """Слепое парное сравнение: кто в A, а кто в B, решает хеш номера пункта. Возвращает (победитель: orig|new|tie, разбор)."""
    swap = hashlib.sha1(seed.encode()).digest()[0] % 2 == 1  # swap: A = новая, B = исходная
    a, b = (new_patch, orig_patch) if swap else (orig_patch, new_patch)
    cap = 120_000
    prompt = JUDGE_PROMPT.format(task=task, a=a[:cap], b=b[:cap])
    cmd = ["claude", "-p", "--model", JUDGE_MODEL, "--output-format", "json", "--permission-mode", "dontAsk",
           "--no-session-persistence", "--setting-sources", "user", "--strict-mcp-config",
           "--max-budget-usd", "3", "--allowedTools=Read,Grep,Glob"]
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_AUTO_COMPACT_WINDOW"}
    res = sh(*cmd, cwd=wt, input=prompt, check=False, env=env, timeout=1200)
    try:
        data = json.loads(res.stdout)
        text = data.get("result") or ""
        cost = data.get("total_cost_usd") or 0
    except ValueError:
        return None, f"claude не вернул JSON: {res.stderr[:300]}", 0
    m = re.search(r"WINNER:\s*(A|B|TIE)", text)
    if not m:
        return None, text, cost
    w = m.group(1)
    mapped = "tie" if w == "TIE" else ("new" if (w == "A") == swap else "orig")
    issues = re.search(r"ISSUES:\s*A=(\d+),\s*B=(\d+)", text)
    conf = re.search(r"CONFIDENCE:\s*(\w+)", text)
    extra = {"confidence": conf.group(1) if conf else None}
    if issues:
        ia, ib = int(issues.group(1)), int(issues.group(2))
        extra["issues_new"], extra["issues_orig"] = (ia, ib) if swap else (ib, ia)
    return mapped, text, cost, extra


def replay_item(i, item, args, wt, env, out):
    task = (item["run_dir"] / "task.md").read_text()
    oargs = item["orig"].get("args") or {}
    task_file = out / f"task-{i:02d}.md"
    task_file.write_text(task)
    reset_to(wt, item["parent"])
    freed = drop_stale_test_binaries(env["CARGO_TARGET_DIR"]) if "CARGO_TARGET_DIR" in env else 0
    log(f"[{i}] {item['title']}: база {item['parent'][:8]}, освобождено {freed:.1f} ГБ, свободно {free_gb(wt):.0f} ГБ")
    cmd = ["llm-loop", "run", "-f", str(task_file)]
    for s in oargs.get("scope") or []:
        cmd += ["--scope", s]
    for u in oargs.get("unlock") or []:
        cmd += ["--unlock", u]
    start = time.monotonic()
    p = sh(*cmd, cwd=wt, env=env, check=False)
    (out / f"run-{i:02d}.log").write_text(p.stdout + "\n--- stderr ---\n" + p.stderr)
    run_dir = Path(re.search(r"artifacts: (\S+)", p.stdout).group(1)) if re.search(r"artifacts: (\S+)", p.stdout) else None
    res = json.loads((run_dir / "result.json").read_text()) if run_dir else None
    if res and res["status"] == "INFRA":  # один повтор в той же сессии: сеть, лимиты, зависшие проверки
        log(f"[{i}] INFRA: {res['reason'][:120]}; --continue")
        p = sh("llm-loop", "run", "--continue", str(run_dir), cwd=wt, env=env, check=False)
        (out / f"run-{i:02d}-continue.log").write_text(p.stdout + "\n--- stderr ---\n" + p.stderr)
        m2 = re.search(r"artifacts: (\S+)", p.stdout)
        if m2:
            run_dir = Path(m2.group(1))
            res = json.loads((run_dir / "result.json").read_text())
    wall = time.monotonic() - start
    if not res:
        return {"i": i, "commit": item["commit"][:8], "title": item["title"], "error": p.stderr[-500:]}
    # итоговое состояние нового решения: всё, что осталось в дереве
    sh("git", "add", "-A", cwd=wt)
    new_patch = sh("git", "diff", "--cached", "--no-color", "-D", item["parent"], cwd=wt).stdout
    sh("git", "reset", "-q", cwd=wt)
    last = item.get("last") or item["orig"]
    base_tree, tree = last.get("base_tree"), last.get("tree")
    if (isinstance(base_tree, str) and base_tree
            and isinstance(tree, str) and tree
            and sh("git", "cat-file", "-e", f"{base_tree}^{{tree}}", cwd=wt, check=False).returncode == 0
            and sh("git", "cat-file", "-e", f"{tree}^{{tree}}", cwd=wt, check=False).returncode == 0):
        orig_patch = sh("git", "diff", "--no-color", "-D", base_tree, tree, cwd=wt).stdout
    else:
        commit_parent = item.get("commit_parent") or f"{item['commit']}^"
        orig_patch = sh("git", "diff", "--no-color", "-D", commit_parent, item["commit"], cwd=wt).stdout
    (out / f"new-{i:02d}.patch").write_text(new_patch)
    (out / f"orig-{i:02d}.patch").write_text(orig_patch)
    row = {"i": i, "commit": item["commit"][:8], "title": item["title"], "wall_s": round(wall),
           "orig": metrics(item["run_dir"], item["orig"]), "new": metrics(run_dir, res),
           "new_reason": res["reason"][:200], "final_diff_kb": {"orig": len(orig_patch) // 1024, "new": len(new_patch) // 1024}}
    if new_patch.strip() and not args.no_judge:
        reset_to(wt, item["parent"])  # судья читает код «до»
        try:
            out_j = judge(wt, task, orig_patch, new_patch, f"{item['commit']}")
            winner, text, cost = out_j[0], out_j[1], out_j[2]
            row["judge"] = {"winner": winner, "cost_usd": cost, **(out_j[3] if len(out_j) > 3 else {})}
            (out / f"judge-{i:02d}.md").write_text(text)
        except Exception as e:  # судья не должен ронять серию
            row["judge"] = {"winner": None, "error": str(e)[:200]}
    else:
        row["judge"] = {"winner": None, "error": "нет diff у новой модели" if not new_patch.strip() else "отключён"}
    return row


def fmt_find(f):
    return "?" if not f else "/".join(str(f[s]) for s in SEVERITIES)


def report(rows, model, out):
    done = [r for r in rows if "orig" in r]
    L = [f"# A/B: исходный исполнитель против `{model}` на пунктах эпика", "",
         f"Пунктов: {len(done)} из {len(rows)}. Находки первого ревью — blocker/major/minor/nit. "
         "Время хода — секунды ответа исполнителя (без проверок). «Судья» — слепое сравнение итоговых diff.", "",
         "| # | пункт | статус исх → нов | раунды | ход исправл. | ход, с | diff КБ | 1-е ревью исх → нов | находки исх → нов | судья |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for r in done:
        o, n = r["orig"], r["new"]
        j = r.get("judge", {})
        jt = {"orig": "исходный", "new": "новая", "tie": "ничья"}.get(j.get("winner"), "—")
        if j.get("confidence"):
            jt += f" ({j['confidence']})"
        L.append(f"| {r['i']} | {r['title'][:55]} | {o['status']} → {n['status']} | {o['rounds']} → {n['rounds']} | "
                 f"{o['check_fixes']} → {n['check_fixes']} | {o['impl_s']:.0f} → {n['impl_s'] or 0:.0f} | "
                 f"{o['diff_kb']} → {n['diff_kb']} | {o['first_verdict']} → {n['first_verdict']} | "
                 f"{fmt_find(o['findings'])} → {fmt_find(n['findings'])} | {jt} |")

    def tot(side, key):
        return sum((r[side][key] or 0) for r in done)

    def fsum(side):
        return {s: sum((r[side]["findings"] or {}).get(s, 0) for r in done) for s in SEVERITIES}

    wins = {k: sum(1 for r in done if r.get("judge", {}).get("winner") == k) for k in ("orig", "new", "tie")}
    L += ["", "## Итого", "",
          f"- PASS: исходный {sum(r['orig']['status'] == 'PASS' for r in done)}, новая {sum(r['new']['status'] == 'PASS' for r in done)} из {len(done)}",
          f"- пунктов с раундом ответа на ревью: исходный {sum(bool(r['orig']['rounds']) for r in done)}, новая {sum(bool(r['new']['rounds']) for r in done)}",
          f"- ходов исправления проверок: исходный {tot('orig', 'check_fixes')}, новая {tot('new', 'check_fixes')}",
          f"- время хода исполнителя, мин: исходный {tot('orig', 'impl_s') / 60:.0f}, новая {tot('new', 'impl_s') / 60:.0f}"
          f" (медианы {statistics.median(r['orig']['impl_s'] for r in done) / 60:.1f} и {statistics.median((r['new']['impl_s'] or 0) for r in done) / 60:.1f})",
          f"- находки первого ревью: исходный {fsum('orig')}, новая {fsum('new')}",
          f"- судья: победил исходный {wins['orig']}, новая {wins['new']}, ничья {wins['tie']}",
          "", "Один прогон на пункт, ревьюер и судья недетерминированы: различия в 1–2 пункта — шум."]
    (out / "report.md").write_text("\n".join(L) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".", help="основной репозиторий (по умолчанию текущий)")
    ap.add_argument("--worktree", required=True, help="каталог worktree (создаётся)")
    ap.add_argument("--from", dest="first", help="коммит перед первым пунктом")
    ap.add_argument("--to", dest="last", help="последний коммит эпика")
    ap.add_argument("--runs", help="вместо --from/--to: имена первых запусков пунктов через запятую")
    ap.add_argument("--model", required=True, help="модель исполнителя для переигровки (провайдер/модель opencode)")
    ap.add_argument("--out", default=None, help="каталог результатов (по умолчанию ~/.local/state/llm-loop-ab/<время>)")
    ap.add_argument("--journal-home", default=str(Path.home() / ".local/state/llm-loop-ab"),
                    help="LLM_LOOP_HOME переигровок: отдельный журнал, чтобы не мешать журналу эпика")
    ap.add_argument("--target", default=str(Path.home() / ".cache/llm-loop-ab-target"), help="CARGO_TARGET_DIR переигровок")
    ap.add_argument("--only", help="номера пунктов через запятую (с 1)")
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--min-free-gb", type=float, default=15)
    ap.add_argument("--warmup-cmd", help="прогрев сборки перед серией (по умолчанию для Cargo.toml: cargo test --no-run)")
    args = ap.parse_args()
    repo = Path(args.repo).resolve()
    journal = journal_of(repo, os.environ)
    if args.runs:
        items = load_runs(repo, journal, args.runs.split(","))
    elif args.first and args.last:
        items = load_items(repo, journal, args.first, args.last)
    else:
        sys.exit("нужны --runs или --from и --to")
    if args.list:
        for i, it in enumerate(items, 1):
            print(i, it["commit"][:8], it["orig"]["status"], "R%s" % it["orig"].get("rounds"), it["run_dir"].name,
                  it.get("chain_end", ""), it["title"])
        return 0
    wt = Path(args.worktree).resolve()
    out = Path(args.out) if args.out else Path(args.journal_home) / f"ab-{time.strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    rust = (repo / "Cargo.toml").exists()
    env = {**os.environ, "LLM_LOOP_HOME": args.journal_home, "LLM_LOOP_IMPL_MODEL": args.model}
    if rust:
        env.update(CARGO_TARGET_DIR=args.target, CARGO_PROFILE_DEV_DEBUG="line-tables-only", CARGO_INCREMENTAL="0")
    warmup = args.warmup_cmd or ("cargo test --all-features --locked --no-run" if rust else None)
    if not wt.exists():
        sh("git", "worktree", "add", "-q", "--detach", str(wt), items[0]["parent"], cwd=repo)
        log(f"worktree {wt}")
    results_file = out / "results.json"
    rows = json.loads(results_file.read_text()) if results_file.exists() else []
    done = {r["i"] for r in rows}
    only = {int(x) for x in args.only.split(",")} if args.only else None
    if warmup and not any(r.get("new") for r in rows):  # холодная сборка не должна съесть check_timeout пункта
        reset_to(wt, items[0]["parent"])
        log(f"прогрев сборки ({warmup})…")
        w = subprocess.run(warmup, shell=True, cwd=wt, env=env, capture_output=True, text=True)
        log(f"прогрев: rc={w.returncode}")
    bad_streak = 0
    for i, item in enumerate(items, 1):
        if i in done or (only and i not in only):
            continue
        if free_gb(wt) < args.min_free_gb:
            log(f"свободно меньше {args.min_free_gb} ГБ — останавливаюсь")
            break
        row = replay_item(i, item, args, wt, env, out)
        rows.append(row)
        results_file.write_text(json.dumps(rows, ensure_ascii=False, indent=2))
        report(rows, args.model, out)
        n = row.get("new") or {}
        log(f"[{i}] {n.get('status')} раунды {n.get('rounds')} ход {n.get('impl_s')} с, судья {row.get('judge', {}).get('winner')}")
        bad_streak = bad_streak + 1 if n.get("status") in (None, "INFRA", "SAFETY") else 0
        if bad_streak >= 3:
            log("три подряд INFRA/SAFETY — останавливаюсь, смотрите логи")
            break
    reset_to(wt, items[0]["parent"])
    log(f"готово: {out}/report.md; убрать worktree: git -C {repo} worktree remove --force {wt}"
        + (f"; rm -rf {args.target}" if rust else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
