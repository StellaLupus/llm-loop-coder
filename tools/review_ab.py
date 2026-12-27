#!/usr/bin/env python3
"""A/B ревьюеров llm-loop без шага исправления: новая модель против уже сделанных ревью Sonnet.

Базовая сторона — review-1.md исходных запусков журнала (Sonnet их уже сделал; новых вызовов claude нет).
Новая сторона (opencode, read-only конфиг конвейера) читает тот же diff-0.patch в worktree на коммите
пункта — то же окружающее дерево, что видел исходный ревьюер, — с тем же промптом (task.md + impl.md).
Судья — модель третьего семейства (по умолчанию qwen4-max-preview): слепое парное сравнение двух ревью,
проверка находок по коду. Шаг исправления и валидация не запускаются.

    review_ab.py --repo ~/work_home/tasklerq --worktree ../tasklerq-review-ab \
                 --runs 20261124-025256,20261123-193942,...
    review_ab.py ... --list            только показать пункты
    review_ab.py ... --only 1,3        повторить отдельные пункты

Журнал отдельный: ~/.local/state/llm-loop-ab/review-ab-<время>/ (report.md, results.json, ревью и логи).
Повторный запуск продолжает: пункты, уже записанные в results.json, пропускаются. Один прогон на пункт;
ревьюер и судья недетерминированы — различия в 1–2 пункта шум. Не меняйте во время работы bin/ и skills/
llm-loop-coder и конфиги opencode.
"""
import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

SEVERITIES = ("blocker", "major", "minor", "nit")
TOOL = Path(__file__).resolve().parent.parent / "bin" / "llm-loop"

JUDGE_PROMPT = """Два ревьюера независимо просмотрели один и тот же diff в одном и том же репозитории
(код перед тобой — состояние ПОСЛЕ изменений). Ниже задание, diff и два ревью: A и B. Кто из ревьюеров
полезнее? Кто их писал, неизвестно.

Оценивай по существу: проверь находки каждого по коду (Read/Grep/Glob) — настоящие ли они, с доказательствами;
есть ли ложные находки и вода; что существенное один нашёл, а другой пропустил; адекватна ли severity
(blocker/major — только то, что ломает поведение или безопасность, не стиль). Формат и длина — вторичны.

=== ЗАДАНИЕ ===
{task}

=== DIFF ===
{diff}

=== РЕВЬЮ A ===
{a}

=== РЕВЬЮ B ===
{b}

=== ОТВЕТ ===
Коротко (до 15 строк): какие находки подтвердились, какие ложные, что пропущено у каждого.
Последними четырьмя строками, в точности в таком виде:
WINNER: A|B|TIE
CONFIDENCE: high|medium|low
REAL: A=<число подтверждённых существенных находок>, B=<число>
FALSE: A=<число ложных находок>, B=<число>
"""


def sh(*cmd, cwd=None, check=True, env=None, input=None, timeout=None):
    return subprocess.run(cmd, cwd=cwd, check=check, capture_output=True, text=True, env=env, input=input,
                          timeout=timeout)


def log(msg):
    print(f"[review-ab {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_dl(repo):
    """Модуль конвейера: те же промпты, парсеры вердиктов и read-only конфиг ревьюера."""
    os.chdir(repo)
    loader = importlib.machinery.SourceFileLoader("llm_loop_mod", str(TOOL))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod


def count_findings(text):
    """Находки по severity: строки-заголовки вида `**F1 (major) …` / `### F1 · minor`."""
    out = dict.fromkeys(SEVERITIES, 0)
    for line in (text or "").splitlines():
        if re.match(r"[\s#>*_`\-\[]*F\d+\b", line):
            m = re.search(r"\b(blocker|major|minor|nit)\b", line, re.I)
            if m:
                out[m.group(1).lower()] += 1
    return out


def review_metrics(dl, text):
    verdict, gap = dl.last_verdict(text), dl.coverage_gap(text)
    return {"verdict": verdict, "coverage": "partial" if gap else "full",
            # формат исправен: есть VERDICT и есть строка COVERAGE (full или честный partial)
            "format_ok": verdict is not None and gap != "нет строки COVERAGE в ответе ревьюера",
            "findings": count_findings(text)}


def clean_env(wt):
    """Окружение ревьюера: без профиля эндпоинта оркестратора и порога автосжатия; PWD — worktree."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("ANTHROPIC_") and k != "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
           and k not in ("CLAUDE_CODE_SUBAGENT_MODEL", "CLAUDE_CODE_MAX_CONTEXT_TOKENS",
                         "CLAUDE_CODE_MAX_OUTPUT_TOKENS", "TOKEN_PLAN_API_KEY")}
    env["PWD"] = str(wt)
    return env


def run_opencode_review(dl, prompt, wt, model, out, tag, timeout):
    """Ход ревьюера/судьи через opencode с read-only конфигом. Возвращает (текст, метрики)."""
    env = clean_env(wt)
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(dl.reviewer_config(dl.mcp_server_names()))
    cmd = ["opencode", "run", "--standalone", "--auto", "--format", "json", "--archived",
           "-m", model, "--title", f"review-ab: {tag}", prompt]
    texts, cost, tokens = {}, 0, {}
    start = time.monotonic()
    with open(out / f"{tag}.jsonl", "w") as raw:
        proc = subprocess.Popen(cmd, cwd=wt, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
                                env=env, start_new_session=True)
        try:
            for line in proc.stdout:
                raw.write(line)
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                part = ev.get("part") or {}
                if part.get("type") == "text":
                    texts[part.get("messageID")] = part.get("text", "")
                elif part.get("type") == "step-finish":
                    cost += part.get("cost", 0) or 0
                    tokens = part.get("tokens", {})
                elif ev.get("type") == "error":
                    err = ev.get("error")
                    raise RuntimeError(err.get("message", err) if isinstance(err, dict) else str(err))
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise RuntimeError(f"таймаут {timeout} с")
        finally:
            if proc.poll() is None:
                proc.kill()
    wall = time.monotonic() - start
    if proc.returncode != 0:
        raise RuntimeError(f"opencode rc={proc.returncode}")
    text = list(texts.values())[-1] if texts else ""
    if not text:
        raise RuntimeError("opencode не вернул текст")
    return text, {"wall_s": round(wall), "cost_usd": cost, "tokens": tokens}


def reset_to(wt, rev):
    sh("git", "checkout", "-q", "--detach", "--force", rev, cwd=wt)  # --force: в дереве применённый diff
    sh("git", "reset", "-q", "--hard", cwd=wt)
    sh("git", "clean", "-qfd", cwd=wt)


def judge(dl, wt, task, diff, rev_sonnet, rev_glm, seed, model, out, i, timeout):
    """Слепое сравнение: кто в A, а кто в B, решает хеш номера пункта."""
    swap = hashlib.sha1(seed.encode()).digest()[0] % 2 == 1
    a, b = (rev_glm, rev_sonnet) if swap else (rev_sonnet, rev_glm)
    cap = 120_000
    prompt = JUDGE_PROMPT.format(task=task[:8000], diff=diff[:cap], a=a[:60_000], b=b[:60_000])
    text, m = run_opencode_review(dl, prompt, wt, model, out, f"judge-{i:02d}", timeout)
    (out / f"judge-{i:02d}.md").write_text(text)
    w = re.search(r"WINNER:\s*(A|B|TIE)", text)
    if not w:
        return {"winner": None, "error": "нет строки WINNER", "raw": text[-500:]}
    mapped = "tie" if w.group(1) == "TIE" else ("new" if (w.group(1) == "A") == swap else "base")
    conf = re.search(r"CONFIDENCE:\s*(\w+)", text)
    real = re.search(r"REAL:\s*A=(\d+),\s*B=(\d+)", text)
    false = re.search(r"FALSE:\s*A=(\d+),\s*B=(\d+)", text)
    row = {"winner": mapped, "confidence": conf.group(1) if conf else None}
    if real:
        ra, rb = int(real.group(1)), int(real.group(2))
        row["real_new"], row["real_base"] = (ra, rb) if swap else (rb, ra)
    if false:
        fa, fb = int(false.group(1)), int(false.group(2))
        row["false_new"], row["false_base"] = (fa, fb) if swap else (fb, fa)
    return row


def replay_item(dl, i, item, args, wt, out):
    run_dir, r = item["run_dir"], item["orig"]
    task = (run_dir / "task.md").read_text()
    report = (run_dir / "impl.md").read_text() if (run_dir / "impl.md").exists() else ""
    diff = (run_dir / "diff-0.patch").read_text()
    diff_file = out / f"diff-{i:02d}.patch"
    diff_file.write_text(diff)
    # Состояние для ревью — родитель + diff-0.patch: в точности то, что видел исходный ревьюер.
    # Финальный коммит не годится для пунктов с раундами: в нём находки первого ревью уже исправлены.
    reset_to(wt, item["parent"])
    applied = sh("git", "apply", "--whitespace=nowarn", str(diff_file), cwd=wt, check=False)
    if applied.returncode != 0:
        log(f"[{i}] diff не применился к базе ({applied.stderr[:120]}), беру коммит пункта")
        reset_to(wt, item["commit"])
        stat = sh(
            "git", "diff", "--stat=120",
            item.get("commit_parent") or f"{item['commit']}^", item["commit"],
            cwd=wt,
        ).stdout
    else:
        stat = sh("git", "diff", "--stat=120", cwd=wt).stdout
    oargs = r.get("args") or {}
    dl.RUN["out_of_scope"] = r.get("out_of_scope") or []
    scope = dl.outside_note(type("A", (), {"scope": oargs.get("scope") or []})()) + dl.TASK_SCOPE
    review_rules = dl.base_review_rules(item["parent"]) if hasattr(dl, "base_review_rules") else ""
    prompt = dl.REVIEW_PROMPT.format(task=task, report=report, diff=str(diff_file), scope=scope, stat=stat,
                                     review_rules=review_rules,
                                     review_skill=dl.REVIEW_SKILL, respond_skill=dl.RESPOND_SKILL)
    (out / f"prompt-{i:02d}.md").write_text(prompt)
    log(f"[{i}] {item['title']}: diff {len(diff) // 1024} КБ, коммит {item['commit'][:8]}")

    sonnet_text = (run_dir / "review-1.md").read_text()
    row = {"i": i, "run": run_dir.name, "commit": item["commit"][:8], "title": item["title"],
           "diff_kb": len(diff) // 1024,
           "base": {**review_metrics(dl, sonnet_text),
                    "time_s": (r.get("timings") or {}).get("review"),
                    "cost_usd": r.get("cost_usd") if not r.get("rounds") else None}}
    try:
        new_text, m = run_opencode_review(dl, prompt, wt, args.model, out, f"new-{i:02d}", args.timeout)
        (out / f"new-{i:02d}.md").write_text(new_text)
        row["new"] = {**review_metrics(dl, new_text), **m}
    except Exception as e:
        row["new"] = {"error": str(e)[:300]}
        log(f"[{i}] {args.model}: {e}")
        return row
    if not args.no_judge:
        try:
            row["judge"] = judge(dl, wt, task, diff, sonnet_text, new_text,
                                 f"{item['commit']}", args.judge_model, out, i, args.judge_timeout)
        except Exception as e:
            row["judge"] = {"winner": None, "error": str(e)[:200]}
    return row


def fmt_find(f):
    return "?" if not f else "/".join(str(f.get(s, 0)) for s in SEVERITIES)


def report(rows, args, out):
    done = [r for r in rows if r.get("new") and not r["new"].get("error")]
    new_name = args.model.split("/")[-1]
    L = [f"# A/B ревьюеров: Sonnet (исходные ревью) против `{args.model}`", "",
         f"Пунктов: {len(done)} из {len(rows)}. Без шага исправления. Находки — blocker/major/minor/nit.",
         f"Судья: `{args.judge_model}` (третье семейство), слепое сравнение.", "",
         f"| # | пункт | diff КБ | вердикт S → {new_name} | покрытие S → {new_name} | находки S → {new_name} | время S → {new_name}, с | судья |",
         "|---|---|---|---|---|---|---|---|"]
    for r in done:
        s, g = r["base"], r["new"]
        j = r.get("judge", {})
        jt = {"base": "Sonnet", "new": new_name, "tie": "ничья"}.get(j.get("winner"), "—")
        if j.get("confidence"):
            jt += f" ({j['confidence']})"
        L.append(f"| {r['i']} | {r['title'][:50]} | {r['diff_kb']} | {s['verdict']} → {g['verdict']} | "
                 f"{s['coverage']} → {g['coverage']} | {fmt_find(s['findings'])} → {fmt_find(g['findings'])} | "
                 f"{s['time_s'] or 0:.0f} → {g['wall_s']} | {jt} |")

    def fsum(side):
        return {s: sum((r[side]["findings"] or {}).get(s, 0) for r in done) for s in SEVERITIES}

    wins = {k: sum(1 for r in done if r.get("judge", {}).get("winner") == k) for k in ("base", "new", "tie")}
    gt = [r["new"]["wall_s"] for r in done]
    st = [r["base"]["time_s"] for r in done if r["base"].get("time_s")]
    L += ["", "## Итого", "",
          f"- формат (COVERAGE+VERDICT): Sonnet {sum(r['base']['format_ok'] for r in done)}/{len(done)}, "
          f"{new_name} {sum(r['new']['format_ok'] for r in done)}/{len(done)}",
          f"- находки: Sonnet {fsum('base')}, {new_name} {fsum('new')}",
          f"- время ревью, с: Sonnet медиана {statistics.median(st) if st else 0:.0f}, "
          f"{new_name} медиана {statistics.median(gt) if gt else 0:.0f} (сумма {sum(gt) / 60:.0f} мин)",
          f"- судья: Sonnet {wins['base']}, {new_name} {wins['new']}, ничья {wins['tie']}",
          "", "Один прогон на пункт; базовая сторона — ревью из журнала (то же дерево и diff). "
          "Различия в 1–2 пункта — шум."]
    (out / "report.md").write_text("\n".join(L) + "\n")


def load_items(dl, repo, names):
    items = []
    for raw in names:
        name = raw.strip()
        try:
            run_dir = dl.resolve_run_dir(name, base=dl.RUNS)
        except SystemExit as e:
            sys.exit(f"{name}: не удалось разрешить запуск ({e})")
        res_file = run_dir / "result.json"
        if res_file.is_symlink() or not res_file.is_file():
            sys.exit(f"{name}: нет result.json в {run_dir}")
        r = json.loads(res_file.read_text())
        if not isinstance(r, dict) or r.get("review_only") or not r.get("commit"):
            sys.exit(f"{name}: нужен PASS-пункт с коммитом (не гейт)")
        for f in ("task.md", "diff-0.patch", "review-1.md"):
            if not (run_dir / f).exists():
                sys.exit(f"{name}: нет {f}")
        commit = r["commit"]
        commit_parent = sh("git", "rev-parse", f"{commit}^", cwd=repo).stdout.strip()
        orig_head = r.get("head")
        if (isinstance(orig_head, str) and orig_head
                and sh("git", "rev-parse", "--verify", f"{orig_head}^{{commit}}", cwd=repo, check=False).returncode == 0):
            parent = orig_head
        else:
            parent = commit_parent
        items.append({
            "commit": commit, "parent": parent, "commit_parent": commit_parent,
            "run_dir": run_dir, "orig": r,
            "title": sh("git", "log", "-1", "--format=%s", commit, cwd=repo).stdout.strip()[:90],
        })
    return items


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", default=".", help="основной репозиторий проекта")
    ap.add_argument("--worktree", required=True, help="каталог worktree (создаётся)")
    ap.add_argument("--runs", required=True, help="имена запусков через запятую (PASS с коммитом)")
    ap.add_argument("--model", default="alibaba-token-plan/glm-5.3", help="новый ревьюер (провайдер/модель)")
    ap.add_argument("--judge-model", default="alibaba-token-plan/qwen4-max-preview",
                    help="судья третьего семейства")
    ap.add_argument("--out", default=None)
    ap.add_argument("--journal-home", default=str(Path.home() / ".local/state/llm-loop-ab"))
    ap.add_argument("--timeout", type=int, default=2400, help="потолок хода ревьюера, с")
    ap.add_argument("--judge-timeout", type=int, default=1200)
    ap.add_argument("--only", help="номера пунктов через запятую (с 1)")
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    repo = Path(args.repo).resolve()
    dl = load_dl(repo)
    items = load_items(dl, repo, args.runs.split(","))
    if args.list:
        for i, it in enumerate(items, 1):
            print(i, it["run_dir"].name, it["orig"]["status"], "R%s" % it["orig"].get("rounds"),
                  f"{(it['orig'].get('diff_bytes') or 0) // 1024}КБ", it["title"])
        return 0
    wt = Path(args.worktree).resolve()
    out = Path(args.out) if args.out else Path(args.journal_home) / f"review-ab-{time.strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    if not wt.exists():
        sh("git", "worktree", "add", "-q", "--detach", str(wt), items[0]["parent"], cwd=repo)
        log(f"worktree {wt}")
    results_file = out / "results.json"
    rows = json.loads(results_file.read_text()) if results_file.exists() else []
    rows = [r for r in rows if not (r.get("new") or {}).get("error")]  # сбойные пункты переигрываются при продолжении
    done = {r["i"] for r in rows}
    only = {int(x) for x in args.only.split(",")} if args.only else None
    bad_streak = 0
    for i, item in enumerate(items, 1):
        if i in done or (only and i not in only):
            continue
        row = replay_item(dl, i, item, args, wt, out)
        rows.append(row)
        results_file.write_text(json.dumps(rows, ensure_ascii=False, indent=2))
        report(rows, args, out)
        g = row.get("new", {})
        log(f"[{i}] вердикт {g.get('verdict')} находки {fmt_find(g.get('findings'))} "
            f"{g.get('wall_s')} с, судья {row.get('judge', {}).get('winner')}")
        bad_streak = bad_streak + 1 if g.get("error") else 0
        if bad_streak >= 3:
            log("три подряд сбоя — останавливаюсь, смотрите логи")
            break
    reset_to(wt, items[0]["parent"])
    log(f"готово: {out}/report.md; убрать worktree: git -C {repo} worktree remove --force {wt}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
