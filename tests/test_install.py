"""Тесты install.sh, --version и llm-loop update: git-клон, релизная установка, SHA-256 и откат."""
import contextlib
import hashlib
import http.server
import io
import os
import re
import shutil
import subprocess
import tarfile
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INSTALL = REPO / "install.sh"
BIN = REPO / "bin" / "llm-loop"
SKILLS = ("llm-loop", "llm-loop-epic")


def tool_bin(tmp_path, clients):
    """PATH только из нужных утилит: системные каталоги не должны приносить настоящие claude/opencode/agy."""
    bindir = tmp_path / "path"
    bindir.mkdir(exist_ok=True)
    for tool in ("python3", "ln", "mkdir", "rm", "dirname", "env"):
        found = shutil.which(tool)
        assert found, tool
        link = bindir / tool
        if not link.exists():
            link.symlink_to(found)
    for client in clients:
        link = bindir / client
        if not link.exists():
            link.symlink_to(shutil.which("true") or "/bin/true")
    return bindir


def run_install(tmp_path, clients, *args):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    bindir = tool_bin(tmp_path, clients)
    env = {**os.environ, "HOME": str(home), "PATH": str(bindir)}
    for key in ("LLM_LOOP_BIN_DIR", "LLM_LOOP_SKILLS_DIR", "LLM_LOOP_INSTALL_DIR",
                "LLM_LOOP_VERSION", "LLM_LOOP_RELEASE_BASE_URL"):
        env.pop(key, None)
    p = subprocess.run(["/bin/sh", str(INSTALL), *args], env=env, capture_output=True, text=True)
    return p, home


def skill_dirs(home):
    return [home / ".claude" / "skills", home / ".config" / "opencode" / "skills",
            home / ".gemini" / "config" / "skills"]


def test_install_with_one_client_links_all_three_dirs_without_warnings(tmp_path):
    p, home = run_install(tmp_path, ["agy"])
    assert p.returncode == 0, p.stderr
    assert "предупрежд" not in p.stderr
    for d in skill_dirs(home):
        for skill in SKILLS:
            link = d / skill
            assert link.is_symlink() and link.resolve() == (REPO / "skills" / skill).resolve()
    assert (home / ".local" / "bin" / "llm-loop").is_symlink()


def test_install_without_any_client_fails_and_creates_no_links(tmp_path):
    p, home = run_install(tmp_path, [])
    assert p.returncode != 0 and p.stderr.strip()
    assert "claude" in p.stderr and "opencode" in p.stderr and "agy" in p.stderr
    for d in skill_dirs(home):
        for skill in SKILLS:
            assert not (d / skill).exists()
    assert not (home / ".local" / "bin" / "llm-loop").exists()


def test_uninstall_removes_links_from_all_three_dirs(tmp_path):
    p, home = run_install(tmp_path, ["claude"])
    assert p.returncode == 0, p.stderr
    p, _ = run_install(tmp_path, ["claude"], "--uninstall")
    assert p.returncode == 0, p.stderr
    for d in skill_dirs(home):
        for skill in SKILLS:
            assert not (d / skill).is_symlink() and not (d / skill).exists()
    assert not (home / ".local" / "bin" / "llm-loop").is_symlink()


def test_uninstall_with_missing_link_continues_and_is_idempotent(tmp_path):
    p, home = run_install(tmp_path, ["claude"])
    assert p.returncode == 0, p.stderr
    (home / ".claude" / "skills" / "llm-loop").unlink()  # частично уже удалённый набор не должен обрывать uninstall
    p, _ = run_install(tmp_path, ["claude"], "--uninstall")
    assert p.returncode == 0, p.stderr
    for d in skill_dirs(home):
        for skill in SKILLS:
            assert not (d / skill).exists()
    p, _ = run_install(tmp_path, ["claude"], "--uninstall")  # повторный uninstall безвреден
    assert p.returncode == 0, p.stderr


def test_skills_dir_override_installs_only_there(tmp_path):
    home = tmp_path / "override"
    bindir = tool_bin(tmp_path, ["opencode"])
    env = {**os.environ, "HOME": str(home), "PATH": str(bindir), "LLM_LOOP_SKILLS_DIR": str(tmp_path / "skills")}
    p = subprocess.run(["/bin/sh", str(INSTALL)], env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    for skill in SKILLS:
        assert (tmp_path / "skills" / skill).is_symlink()
        assert not (home / ".claude" / "skills" / skill).exists()


def _make_release_bytes(tag, *, version_override=None, extra_members=()):
    """Собирает tar.gz в формате release.yml (с корневым префиксом llm-loop-coder-<tag>/)."""
    prefix = f"llm-loop-coder-{tag}"
    buf = io.BytesIO()
    bin_bytes = BIN.read_bytes()
    if version_override is not None:
        bin_text = bin_bytes.decode("utf-8")
        patched, count = re.subn(r'^VERSION\s*=\s*"[^"]+"', f'VERSION = "{version_override}"', bin_text, count=1, flags=re.M)
        assert count == 1, "VERSION constant not found in bin/llm-loop"
        bin_bytes = patched.encode("utf-8")
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        def add_bytes(rel, data, mode=0o644):
            info = tarfile.TarInfo(name=f"{prefix}/{rel}")
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))

        add_bytes("bin/llm-loop", bin_bytes, mode=0o755)
        add_bytes("install.sh", INSTALL.read_bytes(), mode=0o755)
        add_bytes("README.md", (REPO / "README.md").read_bytes(), mode=0o644)
        for skill_file in sorted((REPO / "skills").rglob("*")):
            if skill_file.is_file():
                rel = skill_file.relative_to(REPO).as_posix()
                add_bytes(rel, skill_file.read_bytes(), mode=0o644)
        for name, data in extra_members:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    archive_bytes = buf.getvalue()
    sha = hashlib.sha256(archive_bytes).hexdigest()
    return archive_bytes, f"{sha}  llm-loop-coder-{tag}.tar.gz\n".encode("utf-8")


@contextlib.contextmanager
def _fake_release_server(releases, latest_ref):
    """Локальный HTTP-сервер, имитирующий GitHub Releases: /releases/latest (302) и /releases/download/<tag>/..."""
    state = {"latest": latest_ref, "releases": releases}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_HEAD(self):
            self._handle(head_only=True)

        def do_GET(self):
            self._handle(head_only=False)

        def _handle(self, *, head_only):
            if self.path == "/releases/latest":
                self.send_response(302)
                self.send_header("Location", f"/releases/tag/{state['latest']}")
                self.end_headers()
                return
            m = re.fullmatch(r"/releases/download/([^/]+)/([^/]+)", self.path)
            if m:
                tag, name = m.group(1), m.group(2)
                rel = state["releases"].get(tag)
                if rel and name in rel:
                    body = rel[name]
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    if not head_only:
                        self.wfile.write(body)
                    return
            self.send_response(404)
            self.end_headers()

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        yield f"http://127.0.0.1:{port}/releases", state
    finally:
        srv.shutdown()
        srv.server_close()


def _release_env(tmp_path, clients=("claude",), **extra):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    bindir = tool_bin(tmp_path, list(clients))
    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": f"{home / '.local' / 'bin'}:{bindir}",
    }
    for key in ("LLM_LOOP_BIN_DIR", "LLM_LOOP_SKILLS_DIR", "LLM_LOOP_INSTALL_DIR",
                "LLM_LOOP_VERSION", "LLM_LOOP_RELEASE_BASE_URL"):
        env.pop(key, None)
    env.update(extra)
    return env, home


def test_cli_version_works_outside_git_repo(tmp_path):
    p = subprocess.run([str(BIN), "--version"], cwd=tmp_path, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert re.fullmatch(r"llm-loop \d+\.\d+\.\d+(?:-[A-Za-z0-9._-]+)?", p.stdout.strip()), p.stdout


def test_install_from_unpacked_release_copies_to_install_dir_and_uninstalls(tmp_path):
    unpacked = tmp_path / "unpacked"
    (unpacked / "bin").mkdir(parents=True)
    shutil.copy2(BIN, unpacked / "bin" / "llm-loop")
    shutil.copy2(INSTALL, unpacked / "install.sh")
    shutil.copytree(REPO / "skills", unpacked / "skills")

    install_dir = tmp_path / "opt" / "llm-loop-coder"
    env, home = _release_env(tmp_path, LLM_LOOP_INSTALL_DIR=str(install_dir))
    p = subprocess.run(["/bin/sh", str(unpacked / "install.sh")], env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr

    # Удаляем распакованный источник: установленная копия и все симлинки должны продолжать работать.
    shutil.rmtree(unpacked)
    assert (install_dir / "current").is_symlink()
    ver = subprocess.run([str(home / ".local" / "bin" / "llm-loop"), "--version"],
                         cwd=tmp_path, env=env, capture_output=True, text=True)
    assert ver.returncode == 0, ver.stderr
    assert ver.stdout.strip().startswith("llm-loop ")
    for d in skill_dirs(home):
        for skill in SKILLS:
            link = d / skill
            assert link.is_symlink()
            assert (link / "SKILL.md").is_file()
            assert str(install_dir / "current") in os.readlink(link)

    # Uninstall из релизной установки удаляет симлинки и сам каталог install_dir даже без LLM_LOOP_INSTALL_DIR в env.
    u_env = {k: v for k, v in env.items() if k != "LLM_LOOP_INSTALL_DIR"}
    u = subprocess.run(["/bin/sh", str(install_dir / "current" / "install.sh"), "--uninstall"],
                       env=u_env, capture_output=True, text=True)
    assert u.returncode == 0, u.stderr
    assert not install_dir.exists()
    assert not (home / ".local" / "bin" / "llm-loop").exists()
    for d in skill_dirs(home):
        for skill in SKILLS:
            assert not (d / skill).exists()


def test_install_via_stdin_downloads_verifies_sha256_and_installs(tmp_path):
    tar_bytes, sums_bytes = _make_release_bytes("v1.0.0", version_override="1.0.0")
    releases = {"v1.0.0": {"llm-loop-coder-v1.0.0.tar.gz": tar_bytes, "SHA256SUMS": sums_bytes}}
    with _fake_release_server(releases, "v1.0.0") as (base_url, _):
        install_dir = tmp_path / "share" / "llm-loop-coder"
        env, home = _release_env(tmp_path, LLM_LOOP_INSTALL_DIR=str(install_dir),
                                 LLM_LOOP_RELEASE_BASE_URL=base_url)
        p = subprocess.run(["/bin/sh"], input=INSTALL.read_text(encoding="utf-8"),
                           cwd=tmp_path, env=env, capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        assert (install_dir / "releases" / "v1.0.0" / "bin" / "llm-loop").is_file()
        assert (install_dir / "current").is_symlink()
        ver = subprocess.run([str(home / ".local" / "bin" / "llm-loop"), "--version"],
                             cwd=tmp_path, env=env, capture_output=True, text=True)
        assert ver.returncode == 0, ver.stderr
        assert ver.stdout.strip() == "llm-loop 1.0.0"
        for d in skill_dirs(home):
            for skill in SKILLS:
                assert (d / skill / "SKILL.md").is_file()


def test_install_via_stdin_rejects_corrupted_checksum(tmp_path):
    tar_bytes, _ = _make_release_bytes("v1.0.0", version_override="1.0.0")
    bad_sums = b"0" * 64 + b"  llm-loop-coder-v1.0.0.tar.gz\n"
    releases = {"v1.0.0": {"llm-loop-coder-v1.0.0.tar.gz": tar_bytes, "SHA256SUMS": bad_sums}}
    with _fake_release_server(releases, "v1.0.0") as (base_url, _):
        install_dir = tmp_path / "share" / "llm-loop-coder"
        env, home = _release_env(tmp_path, LLM_LOOP_INSTALL_DIR=str(install_dir),
                                 LLM_LOOP_RELEASE_BASE_URL=base_url)
        p = subprocess.run(["/bin/sh"], input=INSTALL.read_text(encoding="utf-8"),
                           cwd=tmp_path, env=env, capture_output=True, text=True)
        assert p.returncode != 0
        assert not (install_dir / "current").exists()
        assert not (home / ".local" / "bin" / "llm-loop").exists()


def test_install_via_stdin_rejects_tar_path_traversal(tmp_path):
    tar_bytes, sums_bytes = _make_release_bytes(
        "v1.0.0", version_override="1.0.0", extra_members=[("../evil.txt", b"pwned")]
    )
    releases = {"v1.0.0": {"llm-loop-coder-v1.0.0.tar.gz": tar_bytes, "SHA256SUMS": sums_bytes}}
    with _fake_release_server(releases, "v1.0.0") as (base_url, _):
        install_dir = tmp_path / "share" / "llm-loop-coder"
        env, home = _release_env(tmp_path, LLM_LOOP_INSTALL_DIR=str(install_dir),
                                 LLM_LOOP_RELEASE_BASE_URL=base_url)
        p = subprocess.run(["/bin/sh"], input=INSTALL.read_text(encoding="utf-8"),
                           cwd=tmp_path, env=env, capture_output=True, text=True)
        assert p.returncode != 0
        assert not (install_dir / "releases" / "evil.txt").exists()
        assert not (install_dir / "evil.txt").exists()
        assert not (home / ".local" / "bin" / "llm-loop").exists()


def test_cli_update_check_upgrade_prune_and_rollback(tmp_path):
    t10, s10 = _make_release_bytes("v1.0.0", version_override="1.0.0")
    t11, s11 = _make_release_bytes("v1.1.0", version_override="1.1.0")
    t12, s12 = _make_release_bytes("v1.2.0", version_override="1.2.0")
    releases = {
        "v1.0.0": {"llm-loop-coder-v1.0.0.tar.gz": t10, "SHA256SUMS": s10},
        "v1.1.0": {"llm-loop-coder-v1.1.0.tar.gz": t11, "SHA256SUMS": s11},
        "v1.2.0": {"llm-loop-coder-v1.2.0.tar.gz": t12, "SHA256SUMS": s12},
    }
    with _fake_release_server(releases, "v1.0.0") as (base_url, state):
        install_dir = tmp_path / "share" / "llm-loop-coder"
        env, home = _release_env(tmp_path, LLM_LOOP_INSTALL_DIR=str(install_dir),
                                 LLM_LOOP_RELEASE_BASE_URL=base_url)
        # 1. Начальная установка v1.0.0
        p = subprocess.run(["/bin/sh"], input=INSTALL.read_text(encoding="utf-8"),
                           cwd=tmp_path, env=env, capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        cli = str(home / ".local" / "bin" / "llm-loop")

        # 2. Вышел v1.1.0: --check сообщает об обновлении, но не меняет установку
        state["latest"] = "v1.1.0"
        chk = subprocess.run([cli, "update", "--check"], cwd=tmp_path, env=env, capture_output=True, text=True)
        assert chk.returncode == 0, chk.stderr
        assert "1.0.0" in chk.stdout and "v1.1.0" in chk.stdout
        assert subprocess.check_output([cli, "--version"], cwd=tmp_path, env=env, text=True).strip() == "llm-loop 1.0.0"

        # 3. Обновление до v1.1.0
        up1 = subprocess.run([cli, "update"], cwd=tmp_path, env=env, capture_output=True, text=True)
        assert up1.returncode == 0, up1.stderr
        assert subprocess.check_output([cli, "--version"], cwd=tmp_path, env=env, text=True).strip() == "llm-loop 1.1.0"
        assert sorted(d.name for d in (install_dir / "releases").iterdir()) == ["v1.0.0", "v1.1.0"]

        # 4. Повторный update идемпотентен
        up_same = subprocess.run([cli, "update"], cwd=tmp_path, env=env, capture_output=True, text=True)
        assert up_same.returncode == 0, up_same.stderr
        assert "v1.1.0" in up_same.stdout

        # 5. Обновление до v1.2.0 подчищает v1.0.0 (остаются текущая и 1 предыдущая)
        state["latest"] = "v1.2.0"
        up2 = subprocess.run([cli, "update"], cwd=tmp_path, env=env, capture_output=True, text=True)
        assert up2.returncode == 0, up2.stderr
        assert subprocess.check_output([cli, "--version"], cwd=tmp_path, env=env, text=True).strip() == "llm-loop 1.2.0"
        assert sorted(d.name for d in (install_dir / "releases").iterdir()) == ["v1.1.0", "v1.2.0"]

        # 6. Откат на v1.1.0 через --version
        rb = subprocess.run([cli, "update", "--version", "v1.1.0"], cwd=tmp_path, env=env, capture_output=True, text=True)
        assert rb.returncode == 0, rb.stderr
        assert subprocess.check_output([cli, "--version"], cwd=tmp_path, env=env, text=True).strip() == "llm-loop 1.1.0"


def test_cli_update_on_git_clone_prints_instructions_without_network(tmp_path):
    env, _ = _release_env(tmp_path, LLM_LOOP_RELEASE_BASE_URL="http://127.0.0.1:1/unreachable")
    p = subprocess.run([str(BIN), "update"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert "git -C" in p.stdout and "pull --ff-only" in p.stdout


def test_cli_update_rejects_bad_checksum_and_keeps_current_install(tmp_path):
    t10, s10 = _make_release_bytes("v1.0.0", version_override="1.0.0")
    t11, _ = _make_release_bytes("v1.1.0", version_override="1.1.0")
    releases = {
        "v1.0.0": {"llm-loop-coder-v1.0.0.tar.gz": t10, "SHA256SUMS": s10},
        "v1.1.0": {"llm-loop-coder-v1.1.0.tar.gz": t11, "SHA256SUMS": b"f" * 64 + b"  llm-loop-coder-v1.1.0.tar.gz\n"},
    }
    with _fake_release_server(releases, "v1.0.0") as (base_url, state):
        install_dir = tmp_path / "share" / "llm-loop-coder"
        env, home = _release_env(tmp_path, LLM_LOOP_INSTALL_DIR=str(install_dir),
                                 LLM_LOOP_RELEASE_BASE_URL=base_url)
        assert subprocess.run(["/bin/sh"], input=INSTALL.read_text(encoding="utf-8"),
                              cwd=tmp_path, env=env, capture_output=True, text=True).returncode == 0
        cli = str(home / ".local" / "bin" / "llm-loop")
        state["latest"] = "v1.1.0"
        bad = subprocess.run([cli, "update"], cwd=tmp_path, env=env, capture_output=True, text=True)
        assert bad.returncode == 3  # EXIT_SAFETY
        assert subprocess.check_output([cli, "--version"], cwd=tmp_path, env=env, text=True).strip() == "llm-loop 1.0.0"


def test_cli_update_rejects_invalid_version_tag(tmp_path):
    p = subprocess.run([str(BIN), "update", "--version", "../evil"], cwd=tmp_path, capture_output=True, text=True)
    assert p.returncode == 64  # EXIT_USAGE
    assert "git-репозитория" not in p.stderr
    assert "верс" in p.stderr.lower() or "тег" in p.stderr.lower()


def test_cli_repo_commands_still_require_git_repo(tmp_path):
    p = subprocess.run([str(BIN), "home"], cwd=tmp_path, capture_output=True, text=True)
    assert p.returncode == 64
    assert "git-репозитория" in p.stderr


def test_cli_update_blocked_inside_executor_turn(tmp_path):
    env = {**os.environ, "LLM_LOOP_TURN": "1"}
    p = subprocess.run([str(BIN), "update", "--check"], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert p.returncode == 3  # EXIT_SAFETY
