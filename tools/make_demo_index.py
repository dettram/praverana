"""Минимальный индекс для CI: демо-цитата «п. 99.99.99» должна не найтись.

  python tools/make_demo_index.py demo-index.sqlite
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS docs(id INTEGER PRIMARY KEY, rel TEXT, code TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS clauses(doc_id INTEGER, code TEXT, clause TEXT, page INTEGER, title TEXT);
CREATE TABLE IF NOT EXISTS chunks(doc_id INTEGER, page INTEGER, text TEXT);
"""


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "demo-index.sqlite")
    if out.exists():
        out.unlink()
    db = sqlite3.connect(out)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO docs VALUES(1, 'СП 5.03.01-2020.pdf', 'СП 5.03.01-2020', 'ok')")
    db.execute(
        "INSERT INTO chunks VALUES(1, 1, "
        "'Текст СП 5.03.01-2020 без нужного пункта для проверки демо.')"
    )
    db.commit()
    db.close()
    print(f"demo index: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
