import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_packaging_files_exist():
    assert (ROOT / "pyproject.toml").exists()
    assert (ROOT / "uv.lock").exists()
    assert (ROOT / "start-praverana.cmd").exists()
    assert (ROOT / "tools" / "start-praverana.ps1").exists()
    assert (ROOT / "tools" / "build-portable.ps1").exists()
    assert (ROOT / "packaging" / "start-portable.cmd").exists()
    assert (ROOT / "packaging" / "README-portable.md").exists()


def test_runtime_dependencies_are_declared():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = " ".join(data["project"]["dependencies"])
    for package in ("fastapi", "uvicorn", "python-docx", "pypdf",
                    "python-multipart", "openpyxl"):
        assert package in deps
