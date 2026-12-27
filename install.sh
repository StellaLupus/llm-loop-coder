#!/bin/sh
# Ставит llm-loop глобально симлинками: команда в ~/.local/bin, skills llm-loop и llm-loop-epic — в глобальные
# каталоги всех трёх клиентов: ~/.claude/skills, ~/.config/opencode/skills, ~/.gemini/config/skills.
#
# Режимы запуска:
#   1) из git-клона:               ./install.sh            (симлинки прямо в клон; обновление = git pull)
#   2) из распакованного релиза:   ./install.sh            (копирует в ~/.local/share/llm-loop-coder/releases/<tag>)
#   3) одной командой из GitHub:   curl -fsSL https://github.com/StellaLupus/llm-loop-coder/releases/latest/download/install.sh | sh
#   4) удаление:                   ./install.sh --uninstall
#
# Переменные окружения:
#   LLM_LOOP_BIN_DIR          каталог для бинарника (по умолчанию ~/.local/bin)
#   LLM_LOOP_SKILLS_DIR       один каталог для skills вместо трёх клиентских
#   LLM_LOOP_INSTALL_DIR      каталог релизной установки (по умолчанию ${XDG_DATA_HOME:-~/.local/share}/llm-loop-coder)
#   LLM_LOOP_VERSION          конкретный тег версии (например v1.0.0) при скачивании с GitHub
#   LLM_LOOP_RELEASE_BASE_URL базовый URL релизов (по умолчанию https://github.com/StellaLupus/llm-loop-coder/releases)
set -eu

bin_dir=${LLM_LOOP_BIN_DIR:-$HOME/.local/bin}
install_dir=${LLM_LOOP_INSTALL_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/llm-loop-coder}
release_base_url=${LLM_LOOP_RELEASE_BASE_URL:-https://github.com/StellaLupus/llm-loop-coder/releases}

if [ -n "${LLM_LOOP_SKILLS_DIR:-}" ]; then
    skills_dirs=$LLM_LOOP_SKILLS_DIR
else
    skills_dirs="$HOME/.claude/skills
$HOME/.config/opencode/skills
$HOME/.gemini/config/skills"
fi

script_dir=""
if [ -f "$0" ]; then
    cand=$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)
    if [ -n "$cand" ] && [ -f "$cand/bin/llm-loop" ] && [ -d "$cand/skills/llm-loop" ]; then
        script_dir=$cand
    fi
fi

is_git_clone=0
if [ -n "$script_dir" ] && [ -e "$script_dir/.git" ]; then
    is_git_clone=1
fi

check_target() {
    if [ -e "$1" ] && [ ! -L "$1" ]; then
        echo "install: $1 уже существует и не симлинк; уберите вручную" >&2
        exit 1
    fi
}

link() { # источник цель
    check_target "$2"
    ln -sfn "$1" "$2"
    echo "  $2 -> $1"
}

# Каталоги разделены переводом строки: пробелы внутри пути допустимы.
each_dir() { # команда каталог...
    old_ifs=$IFS
    IFS='
'
    for d in $skills_dirs; do
        if [ -n "$d" ]; then
            "$@" "$d"
        fi
    done
    IFS=$old_ifs
}

check_skills_targets() {
    for s in llm-loop llm-loop-epic; do
        check_target "$1/$s"
    done
}

link_skills_from() { # корень_источника каталог_цели
    for s in llm-loop llm-loop-epic; do
        link "$1/skills/$s" "$2/$s"
    done
}

unlink_from() {
    for s in llm-loop llm-loop-epic; do
        if [ -L "$1/$s" ]; then
            rm "$1/$s"
            echo "  удалён $1/$s"
        fi
    done
}

require_prereqs() {
    python3 - <<'PY' || { echo "install: нужен python >= 3.11 (tomllib)" >&2; exit 1; }
import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)
PY
    # Достаточно любого из трёх клиентов: остальные могут быть не установлены — предупреждать о них не нужно.
    found=0
    for tool in claude opencode agy; do
        if command -v "$tool" >/dev/null 2>&1; then
            found=1
        fi
    done
    if [ "$found" -eq 0 ]; then
        echo "install: не найден ни один из claude, opencode, agy в PATH; установите хотя бы один клиент" >&2
        exit 1
    fi
}

link_all_from() { # корень_источника
    src_root=$1
    check_target "$bin_dir/llm-loop"
    each_dir check_skills_targets
    mkdir -p "$bin_dir"
    each_dir mkdir -p
    echo "ставлю:"
    link "$src_root/bin/llm-loop" "$bin_dir/llm-loop"
    old_ifs=$IFS
    IFS='
'
    for d in $skills_dirs; do
        if [ -n "$d" ]; then
            link_skills_from "$src_root" "$d"
        fi
    done
    IFS=$old_ifs
}

switch_current() { # install_dir tag
    python3 - "$1" "$2" <<'PY'
import os, sys
from pathlib import Path

install_dir, tag = Path(sys.argv[1]), sys.argv[2]
tmp = install_dir / f".current.tmp.{os.getpid()}"
if tmp.exists() or tmp.is_symlink():
    tmp.unlink()
os.symlink(f"releases/{tag}", tmp)
os.replace(tmp, install_dir / "current")
PY
}

mode=${1:-}

if [ "$mode" = "--uninstall" ]; then
    if [ -L "$bin_dir/llm-loop" ]; then
        rm "$bin_dir/llm-loop"
        echo "  удалён $bin_dir/llm-loop"
    fi
    each_dir unlink_from
    if [ "$is_git_clone" -eq 0 ]; then
        if [ -n "$script_dir" ]; then
            detected_dir=$(python3 - "$script_dir" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1]).resolve()
if p.parent.name == "releases":
    print(p.parent.parent)
PY
            )
            if [ -n "$detected_dir" ]; then
                install_dir=$detected_dir
            fi
        fi
        if [ -d "$install_dir" ] && { [ -d "$install_dir/releases" ] || [ -L "$install_dir/current" ]; }; then
            python3 - "$install_dir" <<'PY'
import shutil, sys
shutil.rmtree(sys.argv[1])
PY
            echo "  удалён $install_dir"
        fi
    fi
    exit 0
fi

require_prereqs

if [ "$mode" = "--link-only" ]; then
    if [ -z "$script_dir" ]; then
        echo "install: --link-only требует запуска из каталога релиза" >&2
        exit 1
    fi
    tag=$(python3 - "$script_dir" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1]).resolve()
if p.parent.name != "releases":
    sys.exit(1)
print(p.name)
PY
    ) || { echo "install: --link-only допустим только внутри <install_dir>/releases/<tag>" >&2; exit 1; }
    install_dir=$(python3 - "$script_dir" <<'PY'
import sys
from pathlib import Path
print(Path(sys.argv[1]).resolve().parent.parent)
PY
    )
    check_target "$bin_dir/llm-loop"
    each_dir check_skills_targets
    switch_current "$install_dir" "$tag"
    link_all_from "$install_dir/current"
    case ":$PATH:" in *":$bin_dir:"*) ;; *) echo "install: добавьте $bin_dir в PATH" >&2 ;; esac
    echo "готово. В проекте: llm-loop init"
    exit 0
fi

if [ "$is_git_clone" -eq 1 ]; then
    link_all_from "$script_dir"
    case ":$PATH:" in *":$bin_dir:"*) ;; *) echo "install: добавьте $bin_dir в PATH" >&2 ;; esac
    echo "готово. В проекте: llm-loop init"
    exit 0
fi

if [ -n "$script_dir" ]; then
    # Установка из распакованного релизного архива (без .git): копируем в постоянный install_dir/releases/<tag>.
    target_release=$(python3 - "$script_dir" "$install_dir" <<'PY'
import os, re, shutil, sys
from pathlib import Path

src = Path(sys.argv[1]).resolve()
install_dir = Path(sys.argv[2])
text = (src / "bin" / "llm-loop").read_text(encoding="utf-8")
m = re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M)
if not m:
    sys.exit("install: не удалось прочитать VERSION из bin/llm-loop")
tag = f"v{m.group(1)}"
if not re.fullmatch(r"^v\d+\.\d+\.\d+(?:-[A-Za-z0-9._-]+)?$", tag):
    sys.exit(f"install: некорректная версия {tag!r}")
releases_dir = install_dir / "releases"
releases_dir.mkdir(parents=True, exist_ok=True)
prev_tag = None
cur = install_dir / "current"
if cur.is_symlink():
    prev_tag = Path(os.readlink(cur)).name
target = releases_dir / tag
if src != target.resolve():
    stage = releases_dir / f".stage-{tag}-{os.getpid()}"
    backup = releases_dir / f".old-{tag}-{os.getpid()}"
    try:
        (stage / "bin").mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / "bin" / "llm-loop", stage / "bin" / "llm-loop")
        shutil.copy2(src / "install.sh", stage / "install.sh")
        if (src / "README.md").is_file():
            shutil.copy2(src / "README.md", stage / "README.md")
        shutil.copytree(src / "skills", stage / "skills")
        os.chmod(stage / "bin" / "llm-loop", 0o755)
        os.chmod(stage / "install.sh", 0o755)
        if target.exists():
            os.replace(target, backup)
        try:
            os.replace(stage, target)
        except OSError:
            if backup.exists() and not target.exists():
                os.replace(backup, target)
            raise
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
    except BaseException:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
        raise
keep = {tag}
if prev_tag:
    keep.add(prev_tag)
for entry in sorted(releases_dir.iterdir()):
    if entry.name not in keep and re.fullmatch(r"^v\d+\.\d+\.\d+(?:-[A-Za-z0-9._-]+)?$", entry.name):
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
print(target)
PY
    )
    exec /bin/sh "$target_release/install.sh" --link-only
fi

# Режим скачивания релиза (curl ... | sh или отдельно скачанный install.sh).
target_release=$(python3 - "$install_dir" "$release_base_url" "${LLM_LOOP_VERSION:-}" <<'PY'
import hashlib, os, re, shutil, sys, tarfile, tempfile, urllib.error, urllib.parse, urllib.request
from pathlib import Path

TAG_RE = re.compile(r"^v\d+\.\d+\.\d+(?:-[A-Za-z0-9._-]+)?$")
install_dir = Path(sys.argv[1])
base_url = sys.argv[2].rstrip("/")
req_ver = sys.argv[3].strip()
allow_http = bool(os.environ.get("LLM_LOOP_RELEASE_BASE_URL", "").strip())

scheme = urllib.parse.urlparse(base_url).scheme
if scheme not in (("https", "http") if allow_http else ("https",)):
    sys.exit(f"install: неподдерживаемая схема URL релиза: {base_url!r}")

def resolve_latest():
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    opener = urllib.request.build_opener(NoRedirect)
    url = f"{base_url}/latest"
    loc = None
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, headers={"User-Agent": "llm-loop-installer"}, method=method)
        try:
            with opener.open(req, timeout=15) as resp:
                loc = resp.headers.get("Location") or resp.geturl()
                break
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                loc = e.headers.get("Location")
                break
            if method == "HEAD" and e.code == 405:
                continue
            sys.exit(f"install: не удалось узнать последний релиз ({url}): HTTP {e.code}")
        except (urllib.error.URLError, OSError) as e:
            sys.exit(f"install: не удалось узнать последний релиз ({url}): {e}")
    m = re.search(r"/tag/([^/?#]+)", str(loc or ""))
    if not m or not TAG_RE.fullmatch(m.group(1)):
        sys.exit(f"install: не удалось определить тег релиза из ответа {loc!r}")
    return m.group(1)

if req_ver:
    tag = f"v{req_ver}" if req_ver[0].isdigit() else req_ver
    if not TAG_RE.fullmatch(tag):
        sys.exit(f"install: некорректный тег версии: {req_ver!r}")
else:
    tag = resolve_latest()

def fetch(url, max_bytes=32 * 1024 * 1024):
    req = urllib.request.Request(url, headers={"User-Agent": "llm-loop-installer"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            fscheme = urllib.parse.urlparse(resp.geturl()).scheme
            if fscheme != "https" and not (allow_http and fscheme == "http"):
                sys.exit(f"install: небезопасная схема редиректа: {resp.geturl()!r}")
            data = resp.read(max_bytes + 1)
    except urllib.error.HTTPError as e:
        sys.exit(f"install: не удалось скачать {url}: HTTP {e.code}")
    except (urllib.error.URLError, OSError) as e:
        sys.exit(f"install: не удалось скачать {url}: {e}")
    if len(data) > max_bytes:
        sys.exit(f"install: файл {url} превышает допустимый размер")
    return data

archive_name = f"llm-loop-coder-{tag}.tar.gz"
sums = fetch(f"{base_url}/download/{tag}/SHA256SUMS", max_bytes=256 * 1024).decode("utf-8", "replace")
expected = None
for line in sums.splitlines():
    m = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
    if m and m.group(2) == archive_name:
        expected = m.group(1).lower()
        break
if not expected:
    sys.exit(f"install: в SHA256SUMS не найдена запись для {archive_name}")

archive_bytes = fetch(f"{base_url}/download/{tag}/{archive_name}")
actual = hashlib.sha256(archive_bytes).hexdigest()
if actual != expected:
    sys.exit(f"install: контрольная сумма {archive_name} не совпала (ожидалось {expected}, получено {actual})")

releases_dir = install_dir / "releases"
releases_dir.mkdir(parents=True, exist_ok=True)
prev_tag = None
cur = install_dir / "current"
if cur.is_symlink():
    prev_tag = Path(os.readlink(cur)).name
stage = releases_dir / f".stage-{tag}-{os.getpid()}"
backup = releases_dir / f".old-{tag}-{os.getpid()}"
target = releases_dir / tag
try:
    with tempfile.TemporaryDirectory(prefix="llm-loop-install-") as tmp:
        arc = Path(tmp) / archive_name
        arc.write_bytes(archive_bytes)
        stage.mkdir(parents=True, exist_ok=True)
        stage_resolved = stage.resolve()
        with tarfile.open(arc, "r:gz") as tf:
            members = tf.getmembers()
            if not members:
                sys.exit("install: архив релиза пуст")
            normalized = []
            for m in members:
                if not (m.isreg() or m.isdir()):
                    sys.exit(f"install: недопустимый тип записи в архиве: {m.name!r}")
                raw = m.name.replace("\\", "/")
                if raw.startswith("/"):
                    sys.exit(f"install: абсолютный путь в архиве: {m.name!r}")
                parts = [part for part in raw.split("/") if part and part != "."]
                if not parts or any(part == ".." for part in parts):
                    sys.exit(f"install: недопустимый путь в архиве: {m.name!r}")
                normalized.append((m, parts))
            first = normalized[0][1][0]
            strip = all(p[0] == first and (len(p) > 1 or m.isdir()) for m, p in normalized)
            for m, parts in normalized:
                rel_parts = parts[1:] if strip else parts
                if not rel_parts:
                    continue
                dest = stage.joinpath(*rel_parts)
                if not dest.resolve().is_relative_to(stage_resolved):
                    sys.exit(f"install: путь выходит за каталог релиза: {m.name!r}")
                if m.isdir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    src = tf.extractfile(m)
                    if src is None:
                        sys.exit(f"install: не удалось прочитать файл из архива: {m.name!r}")
                    with src, open(dest, "wb") as out:
                        shutil.copyfileobj(src, out)
                    os.chmod(dest, m.mode & 0o777 or 0o644)
        for rel in ("bin/llm-loop", "install.sh", "skills/llm-loop/SKILL.md", "skills/llm-loop-epic/SKILL.md"):
            if not (stage / rel).is_file():
                sys.exit(f"install: в архиве релиза отсутствует обязательный файл: {rel}")
        os.chmod(stage / "bin" / "llm-loop", 0o755)
        os.chmod(stage / "install.sh", 0o755)
    if target.exists():
        os.replace(target, backup)
    try:
        os.replace(stage, target)
    except OSError:
        if backup.exists() and not target.exists():
            os.replace(backup, target)
        raise
    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
except BaseException:
    if stage.exists():
        shutil.rmtree(stage, ignore_errors=True)
    raise

keep = {tag}
if prev_tag:
    keep.add(prev_tag)
for entry in sorted(releases_dir.iterdir()):
    if entry.name not in keep and TAG_RE.fullmatch(entry.name):
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
print(target)
PY
)
exec /bin/sh "$target_release/install.sh" --link-only
