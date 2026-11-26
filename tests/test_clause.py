import json
import sqlite3

import clause
import pytest
from clause import clause_status, docs_for_code, find_clause, parse_citations

SCHEMA = """
CREATE TABLE docs(id INTEGER PRIMARY KEY, rel TEXT, code TEXT, status TEXT);
CREATE TABLE clauses(doc_id INTEGER, code TEXT, clause TEXT, page INTEGER, title TEXT);
CREATE TABLE chunks(doc_id INTEGER, page INTEGER, text TEXT);
"""


@pytest.fixture
def db(tmp_path):
    conn = sqlite3.connect(tmp_path / "index.sqlite")
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO docs VALUES(1, 'СП 5.03.01-2020.pdf', 'СП 5.03.01-2020', 'ok')")
    conn.execute("INSERT INTO chunks VALUES(1, 12, 'Защитный слой принят по п. 6.3.4.1 настоящего СП.')")
    conn.commit()
    try:
        yield conn
    finally:
        conn.close()


def test_docs_for_code_does_not_mix_sn_and_sp(db):
    assert docs_for_code(db, "СП 5.03.01-2020") == [(1, "СП 5.03.01-2020.pdf")]
    assert docs_for_code(db, "СН 5.03.01-2020") == []
    assert docs_for_code(db, "") == []


def test_clause_found_in_chunks(db):
    state, hits = clause_status(db, "СП 5.03.01-2020", "6.3.4.1")
    assert state == "ok"
    assert hits and hits[0]["page"] == 12


def test_clause_found_in_indexed_clauses_table(db):
    db.execute(
        "INSERT INTO clauses VALUES(1, 'СП 5.03.01-2020', '7.1.2', 25, 'Требования к арматуре')"
    )
    state, hits = clause_status(db, "СП 5.03.01-2020", "7.1.2")
    assert state == "ok"
    assert hits == [
        {
            "file": "СП 5.03.01-2020.pdf",
            "page": 25,
            "snippet": "7.1.2 — Требования к арматуре",
        }
    ]


def test_clause_status_without_clauses_table(tmp_path):
    conn = sqlite3.connect(tmp_path / "no_clauses.sqlite")
    try:
        conn.execute("CREATE TABLE docs(id INTEGER PRIMARY KEY, rel TEXT, code TEXT, status TEXT)")
        conn.execute("CREATE TABLE chunks(doc_id INTEGER, page INTEGER, text TEXT)")
        conn.execute("INSERT INTO docs VALUES(1, 'СП 5.03.01-2020.pdf', 'СП 5.03.01-2020', 'ok')")
        conn.execute("INSERT INTO chunks VALUES(1, 8, 'Расчёт по п. 4.2.1.')")
        state, hits = clause_status(conn, "СП 5.03.01-2020", "4.2.1")
        assert state == "ok"
        assert hits[0]["page"] == 8
    finally:
        conn.close()


def test_clause_status_respects_limit_and_empty_chunks(db):
    db.execute("INSERT INTO docs VALUES(2, 'СП 5.03.01-2020-изм1.pdf', 'СП 5.03.01-2020', 'ok')")
    db.execute("INSERT INTO chunks VALUES(2, 3, 'Уточнение п. 6.3.4.1 для плит.')")
    state, hits = clause_status(db, "СП 5.03.01-2020", "6.3.4.1", limit=1)
    assert state == "ok"
    assert len(hits) == 1

    db.execute("INSERT INTO docs VALUES(3, 'СТБ 1110-98.pdf', 'СТБ 1110-98', 'ok')")
    state_empty, hits_empty = clause_status(db, "СТБ 1110-98", "1.1")
    assert state_empty == "no_text"
    assert hits_empty == []


def test_missing_clause_when_text_exists(db):
    state, hits = clause_status(db, "СП 5.03.01-2020", "99.99.99")
    assert state == "no_clause"
    assert hits == []


def test_norm_without_text_is_not_a_missing_clause(db):
    state, hits = clause_status(db, "СП 5.04.01-2021", "99.99.99")
    assert state == "no_text"
    assert hits == []


def test_appendix_found_case_insensitive(db):
    db.execute("INSERT INTO chunks VALUES(1, 40, 'Состав раздела — ПРИЛОЖЕНИЕ Г.')")
    state, hits = clause_status(db, "СП 5.03.01-2020", "Приложение Г")
    assert state == "ok"
    assert hits and hits[0]["page"] == 40


def test_lettered_clause_found(db):
    db.execute("INSERT INTO chunks VALUES(1, 50, 'Требование по п. 6.3.4.1а соблюдается.')")
    state, hits = clause_status(db, "СП 5.03.01-2020", "6.3.4.1а")
    assert state == "ok"
    assert hits and hits[0]["page"] == 50


def test_find_clause_returns_hits_or_empty_list(db):
    hits = find_clause(db, "СП 5.03.01-2020", "6.3.4.1", limit=2)
    assert len(hits) == 1
    assert hits[0]["page"] == 12
    assert find_clause(db, "СП 5.03.01-2020", "99.99.99") == []
    assert find_clause(db, "СП 5.04.01-2021", "1.1") == []


def test_parse_citations_extracts_clauses_tables_and_appendices():
    text = (
        "Принято по СП 5.03.01-2020, п. 6.3.4.1 и СН 2.01.01-2019 табл. 5.1; "
        "см. также СТБ 1300-2014 прил. А и ГОСТ 27751-2014 пункт 4.2."
    )
    parsed = parse_citations(text)
    assert parsed == [
        {"code": "СП 5.03.01-2020", "kind": "п.", "clause": "6.3.4.1"},
        {"code": "СН 2.01.01-2019", "kind": "табл.", "clause": "5.1"},
        {"code": "СТБ 1300-2014", "kind": "прил.", "clause": "А"},
        {"code": "ГОСТ 27751-2014", "kind": "пункт", "clause": "4.2"},
    ]


def test_cli_missing_db_and_modes(tmp_path, db, monkeypatch, capsys):
    missing_db = tmp_path / "missing.sqlite"
    monkeypatch.setattr("sys.argv", ["clause.py", "--db", str(missing_db), "--code", "СП 5.03.01-2020", "--clause", "6.3.4.1"])
    assert clause.main() == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "index not found"

    db_path = tmp_path / "index.sqlite"
    monkeypatch.setattr("sys.argv", ["clause.py", "--db", str(db_path)])
    assert clause.main() == 2
    assert "need --code/--clause or --text" in capsys.readouterr().out

    monkeypatch.setattr("sys.argv", ["clause.py", "--db", str(db_path), "--code", "СП 5.03.01-2020", "--clause", "6.3.4.1", "--json"])
    assert clause.main() == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["state"] == "ok"
    assert out_json["hits"][0]["page"] == 12

    monkeypatch.setattr("sys.argv", ["clause.py", "--db", str(db_path), "--code", "СП 5.03.01-2020", "--clause", "99.99"])
    assert clause.main() == 1
    assert "Пункта нет" in capsys.readouterr().out

    doc = tmp_path / "note.md"
    doc.write_text("Ссылка на СП 5.03.01-2020 п. 6.3.4.1 в расчёте.", encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["clause.py", "--db", str(db_path), "--text", str(doc), "--json"])
    assert clause.main() == 0
    text_res = json.loads(capsys.readouterr().out)
    assert text_res[0]["found"] is True
    assert text_res[0]["state"] == "ok"
