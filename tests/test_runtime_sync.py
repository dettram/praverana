import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SYNC = ROOT / "tools" / "sync-runtime.ps1"
CHECK = ROOT / "tools" / "check-runtime.ps1"

pytestmark = [
    pytest.mark.windows,
    pytest.mark.skipif(
        os.name != "nt" or shutil.which("powershell") is None,
        reason="нужен Windows PowerShell",
    ),
]


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def ps(script: Path, source: Path, target: Path, *extra: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
            "-Source", str(source), "-Target", str(target), *extra,
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def build_source(root: Path) -> None:
    """Мини-дерево, повторяющее раскладку репозитория."""
    write(root, "app/engine.py", "VALUE = 1\n")
    write(root, "app/server.py", "print('server')\n")
    write(root, "app/ui/index.html", "<h1>app</h1>\n")
    write(root, "app/ui/assets/fonts/font.woff2", "font-bytes")
    write(root, "app/__pycache__/engine.cpython-311.pyc", "bytecode")
    write(root, "app/corpus/dump.txt", "corpus")
    write(root, "scripts/check.py", "print('check')\n")
    write(root, "data/registry.csv", "code,status\n")
    write(root, "SKILL.md", "do not copy\n")


def test_check_passes_on_identical_copy(tmp_path):
    source = tmp_path / "repo"
    target = tmp_path / "skill"
    build_source(source)
    shutil.copytree(source, target)

    result = ps(CHECK, source, target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stdout


def test_check_detects_edited_file(tmp_path):
    source = tmp_path / "repo"
    target = tmp_path / "skill"
    build_source(source)
    shutil.copytree(source, target)
    write(target, "app/engine.py", "VALUE = 2\n")

    result = ps(CHECK, source, target)

    assert result.returncode == 1
    assert "DIFF" in result.stdout
    assert "engine.py" in result.stdout


def test_check_detects_missing_file(tmp_path):
    source = tmp_path / "repo"
    target = tmp_path / "skill"
    build_source(source)
    shutil.copytree(source, target)
    (target / "scripts" / "check.py").unlink()

    result = ps(CHECK, source, target)

    assert result.returncode == 1
    assert "MISSING" in result.stdout


def test_check_fails_without_target(tmp_path):
    source = tmp_path / "repo"
    build_source(source)

    result = ps(CHECK, source, tmp_path / "absent")

    assert result.returncode == 1
    assert "target not found" in result.stdout


def test_sync_copies_changed_file_and_skips_cache(tmp_path):
    source = tmp_path / "repo"
    target = tmp_path / "skill"
    build_source(source)
    shutil.copytree(source, target)
    write(source, "app/engine.py", "VALUE = 42\n")
    write(source, "app/extra.py", "NEW = True\n")

    result = ps(SYNC, source, target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "app" / "engine.py").read_text(encoding="utf-8") == "VALUE = 42\n"
    assert (target / "app" / "extra.py").is_file()
    assert "M app\\engine.py" in result.stdout
    assert "A app\\extra.py" in result.stdout
    assert "Restart the live stand" in result.stdout


def test_sync_skips_cache_corpus_and_fonts(tmp_path):
    source = tmp_path / "repo"
    target = tmp_path / "skill"
    build_source(source)

    result = ps(SYNC, source, target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (target / "app" / "engine.py").is_file()
    assert not (target / "app" / "__pycache__").exists()
    assert not (target / "app" / "corpus").exists()
    assert not (target / "app" / "ui" / "assets" / "fonts" / "font.woff2").exists()
    assert not (target / "SKILL.md").exists()


def test_sync_keeps_extras_without_force_and_removes_them_with_force(tmp_path):
    source = tmp_path / "repo"
    target = tmp_path / "skill"
    build_source(source)
    shutil.copytree(source, target)
    write(target, "app/old_module.py", "OLD = True\n")

    kept = ps(SYNC, source, target)

    assert kept.returncode == 0, kept.stdout + kept.stderr
    assert (target / "app" / "old_module.py").is_file()

    forced = ps(SYNC, source, target, "-Force")

    assert forced.returncode == 0, forced.stdout + forced.stderr
    assert not (target / "app" / "old_module.py").exists()
    assert "D app\\old_module.py" in forced.stdout


def test_sync_warns_and_creates_missing_target(tmp_path):
    source = tmp_path / "repo"
    target = tmp_path / "skill"
    build_source(source)

    result = ps(SYNC, source, target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING" in result.stdout
    assert (target / "app" / "engine.py").is_file()


def test_sync_on_identical_trees_reports_up_to_date(tmp_path):
    source = tmp_path / "repo"
    target = tmp_path / "skill"
    build_source(source)
    shutil.copytree(source, target)

    result = ps(SYNC, source, target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "up to date" in result.stdout
