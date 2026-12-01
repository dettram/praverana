import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "scripts" / "build_index.py"


def run(corpus: Path, out: Path, append: bool = False, with_clauses: bool = False):
    cmd = [sys.executable, str(TOOL), "--corpus", str(corpus), "--out", str(out)]
    if append:
        cmd.append("--append")
    if with_clauses:
        cmd.append("--with-clauses")
    return subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def test_append_reindexes_changed_file(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    source = corpus / "norm.txt"
    source.write_text("", encoding="utf-8")
    out = tmp_path / "index.sqlite"

    first = run(corpus, out)
    assert first.returncode == 0, first.stderr
    db = sqlite3.connect(out)
    assert db.execute("SELECT status FROM docs WHERE rel='norm.txt'").fetchone()[0] == "no_text"
    db.close()

    source.write_text("СП 5.03.01-2020. " + "Текст нормы. " * 40, encoding="utf-8")
    second = run(corpus, out, append=True, with_clauses=True)
    assert second.returncode == 0, second.stderr

    db = sqlite3.connect(out)
    status, size = db.execute(
        "SELECT status, size FROM docs WHERE rel='norm.txt'").fetchone()
    chunks = db.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    clauses = db.execute("SELECT COUNT(*) FROM clauses").fetchone()[0]
    db.close()
    assert status == "ok"
    assert size == source.stat().st_size
    assert chunks > 0
    assert clauses == 0
