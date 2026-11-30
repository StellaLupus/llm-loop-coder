"""Тесты install.sh: симлинки skills во все три глобальных каталога клиентов и проверка PATH."""
import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
INSTALL = REPO / "install.sh"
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
    for key in ("LLM_LOOP_BIN_DIR", "LLM_LOOP_SKILLS_DIR"):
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
