"""Офлайн-тесты харвестера: сеть не используется."""
import os, sys
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import harvest_stroydoc as H


def test_clean_strips_html():
    assert H.clean("<b>СН 1.03.04-2020</b><br>Организация&nbsp;строительства") == "СН 1.03.04-2020 Организация строительства"


def test_rows_normalizes_dict():
    assert H.rows([2, {"1": {"docid": "a"}, "2": {"docid": "b"}}]) == [{"docid": "a"}, {"docid": "b"}]


def test_rows_normalizes_list():
    assert H.rows([1, [{"docid": "a"}]]) == [{"docid": "a"}]


def test_rows_empty():
    assert H.rows([0, []]) == []


def test_split_name_bold():
    code, title = H.split_name("<b>ГОСТ 30108-94</b><br>Материалы и изделия")
    assert code == "ГОСТ 30108-94" and title == "Материалы и изделия"


def test_split_name_no_bold():
    code, title = H.split_name("Изменение №1 СН 4.04.01-2019<br>Системы электрооборудования")
    assert code == "Изменение №1 СН 4.04.01-2019" and title == "Системы электрооборудования"


@pytest.mark.parametrize("code,expected", [
    ("СН 1.03.04-2020", "СН"), ("СП 5.03.01-2020", "СП"), ("СНБ 2.04.02-2000", "СНБ"),
    ("ТКП 45-1.01-4-2005 (02250)", "ТКП"), ("ГОСТ 27751-2014", "ГОСТ"),
    ("Изменение № 1 СН 1.02.02-2023", "Изменение"), ("Что-то иное", "иное")])
def test_kind(code, expected):
    assert H.kind(code) == expected


def test_safe_name_windows():
    assert ":" not in H.safe_name('СН 1.03.04-2020: тест/проверка*?"<>|')


def test_norm_code():
    assert H.norm_code("СН\xa0 1.03.04-2020 ") == "СН 1.03.04-2020"


def test_match_key_ignores_spacing():
    assert H.match_key("Изменение №1 СН 1.02.02-2023") == H.match_key("Изменение № 1  СН 1.02.02-2023")


def test_iso_date():
    assert H.iso_to_ru("2021-03-29") == "29.03.2021"
    assert H.iso_to_ru("29.03.2021") == "29.03.2021"
    assert H.iso_to_ru("") == ""


def test_file_stem_fallback():
    assert H.file_stem("", "8104") == "doc-8104"
    assert H.file_stem("СН 1.03.04-2020", "6920") == "СН 1.03.04-2020"


def test_is_inside_repo(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    assert H.is_inside_repo(str(repo / "corpus")) is True
    assert H.is_inside_repo(str(tmp_path / "outside")) is False


def test_text_path_yes(monkeypatch):
    monkeypatch.setattr(H, "post", lambda *a, **k: "temp/12345.pdf\n")
    assert H.text_path("6920") == "temp/12345.pdf"


def test_text_path_empty(monkeypatch):
    monkeypatch.setattr(H, "post", lambda *a, **k: "  ")
    assert H.text_path("8104") is None


def test_registry_row_schema():
    row = H.registry_row(1, "СН 1.03.04-2020", "Организация", "2021-03-29", "0", "6920", "26.11.2026")
    assert len(row) == len(H.HEADER)
    assert row[3] == "СН" and row[4] == "29.03.2021" and row[6] == "действует"
    assert row[7] == ""


def test_status_unknown():
    assert H.registry_row(1, "X", "Y", "", "9", "1", "26.11.2026")[6] == "уточнить"


def test_load_codes(tmp_path):
    p = tmp_path / "reg.csv"
    p.write_text("№;Шифр;Наименование\n1;СН 1.03.04-2020;Организация\n", encoding="utf-8-sig")
    assert H.match_key("СН 1.03.04-2020") in H.load_codes(str(p))
