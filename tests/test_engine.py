import pytest

import engine
from engine import Finding, Scan, build_excerpt, pair_citations, result_dict


@pytest.mark.parametrize("line, expected", [
    ("СП 5.03.01-2020, п. 6.3.4.1", [("СП 5.03.01-2020", "6.3.4.1")]),
    ("СП 5.04.01-2021, п. 5.04.01", []),
    ("СП 5.03.01-2020, п. 7", []),
    ("СП 5.03.01-2020 и СН 1.03.04-2020, п. 7.7", [("СН 1.03.04-2020", "7.7")]),
])
def test_pair_citations(line, expected):
    assert pair_citations(line) == expected


def test_pair_citations_respects_80_chars():
    line = "СП 5.03.01-2020" + " " * 81 + "п. 6.3.4.1"
    assert pair_citations(line) == []


def test_completeness_all_groups(auditor):
    auditor.check_completeness(["ПЗ.docx", "АР-01.docx", "КР-01.docx", "ИОС-01.docx",
                                "ПОС-01.docx", "ППР-01.docx", "Смета.xlsx"])
    assert auditor.scan.findings == []


def test_completeness_missing_groups(auditor):
    auditor.check_completeness([])
    assert len(auditor.scan.findings) == 1
    finding = auditor.scan.findings[0]
    assert finding.severity == "warn"
    assert finding.category == "комплект"
    for title in ("ПЗ", "АР", "КР/КЖ/КМ", "ИОС", "ПОС", "ППР", "Сметы"):
        assert title in finding.message


def test_composition_ppr_missing_blocks(auditor):
    auditor.check_composition("ППР-01.docx", [(1, "Монтаж каркаса и плит перекрытия")])
    assert any("приложения В" in f.message for f in auditor.scan.findings)


def test_composition_km_is_info(auditor):
    auditor.check_composition("ППР-КМ-01.docx", [(1, "монтаж")])
    assert len(auditor.scan.findings) == 1
    assert auditor.scan.findings[0].severity == "info"
    assert "В.2" in auditor.scan.findings[0].message


def test_composition_sgp_skipped(auditor):
    auditor.check_composition("СГП-01.docx", [(1, "стройгенплан")])
    assert auditor.scan.findings == []


def test_composition_pos_disclaimer(auditor):
    auditor.check_composition("ПОС-01.docx", [(1, "Проект организации строительства")])
    assert any("не может служить основанием" in f.message
               for f in auditor.scan.findings)


def test_placeholders_hard_and_soft(auditor):
    auditor.check_placeholders("x.docx", [(1, "ХХХ ___ заполнить по проекту")])
    hard = [f for f in auditor.scan.findings if f.severity == "warn"]
    soft = [f for f in auditor.scan.findings if f.severity == "info"]
    assert len(hard) == 3
    assert len(soft) == 1


def test_signatures_flag_empty_fields(auditor):
    auditor.check_signatures("01-ПЗ.docx", [
        (1, "Разработал: ______\nПроверил: Иванов И.И.\nГИП\nУтверждаю"),
    ])
    findings = [f for f in auditor.scan.findings if f.category == "подписи"]
    assert len(findings) == 3
    assert all(f.severity == "warn" for f in findings)
    assert all("не заполнено поле подписи" in f.message for f in findings)


def test_signatures_skip_filled_and_sentence_use(auditor):
    auditor.check_signatures("01-ПЗ.docx", [
        (1, "Разработал Петров П.П.\nПроверил соответствие проектной документации.\n"
            "Главный инженер проекта: Сидоров С.С."),
    ])
    assert not any(f.category == "подписи" for f in auditor.scan.findings)


def test_signatures_skip_prose_verbs(auditor):
    auditor.check_signatures("02-АР.docx", [
        (1, "Цветовое решение фасадов главный архитектор района согласовал.\n"
            "Расчётную схему каркаса утвердил главный инженер."),
    ])
    assert not any(f.category == "подписи" for f in auditor.scan.findings)


def test_signatures_accept_list_markers(auditor):
    auditor.check_signatures("01-ПЗ.docx", [
        (1, "- Разработал: ___\n2. Проверил:\n• ГИП"),
    ])
    findings = [f for f in auditor.scan.findings if f.category == "подписи"]
    assert len(findings) == 3


def test_signatures_stamp_table_is_info_not_warn(auditor):
    text = "\n".join(["Изм.", "Лист", "№ докум.", "Подпись", "Дата", "Разработал"])
    auditor.check_signatures("KR.txt", [(1, text)])
    findings = [f for f in auditor.scan.findings if f.category == "подписи"]
    assert len(findings) == 1
    assert findings[0].severity == "info"
    assert "по оригиналу" in findings[0].message


def test_dedup_keeps_two_unknown_codes_in_one_file(auditor):
    auditor.registry, auditor.replaced = {}, {}
    auditor.check_norms("03-КР.docx", [(1, "ГОСТ 27751 и СП 8.88.88-2023.")])
    auditor._flush_norms()

    norms = [f for f in auditor.scan.findings if f.category == "нормы"]
    assert len(norms) == 2
    assert {f.norm for f in norms} == {"ГОСТ 27751", "СП 8.88.88-2023"}


def test_no_year_three_segment_code_is_flagged(auditor):
    auditor.registry, auditor.replaced = {}, {}
    auditor.check_norms("02-АР.docx", [(1, "Ограждения по СН 2.02.05.")])
    auditor._flush_norms()

    finding = next(f for f in auditor.scan.findings if f.category == "нормы")
    assert finding.norm == "СН 2.02.05"
    assert "без года" in finding.message


def test_pair_citations_from_long_paragraph():
    line = "А" * 300 + " согласно СП 5.03.01-2020, п. 99.99.99 принимаем бетон."
    citation = engine.extract_citations(line)[0]
    assert pair_citations(citation["context"]) == [("СП 5.03.01-2020", "99.99.99")]


def test_add_deduplicates(auditor):
    finding = Finding("warn", "заглушки", "x.docx", 1, "текст")
    auditor.add(finding)
    auditor.add(finding)
    assert len(auditor.scan.findings) == 1


def test_norms_deduplicate_by_code(auditor):
    auditor.registry, auditor.replaced = {}, {}
    auditor.check_norms("x.docx", [(1, "СНБ 2.04.02-2000"), (2, "СНБ 2.04.02-2000")])
    auditor._flush_norms()
    assert len(auditor.scan.findings) == 1
    assert "2 раз" in auditor.scan.findings[0].message


def test_norms_code_without_year_is_warned(auditor):
    auditor.registry, auditor.replaced = {}, {}
    auditor.check_norms("x.docx", [(1, "СП 5.03.01")])
    auditor._flush_norms()
    finding = next(f for f in auditor.scan.findings if f.category == "нормы")
    assert finding.norm == "СП 5.03.01"
    assert "без года" in finding.message


def test_norms_active_code_skipped(auditor):
    auditor.registry = {"СП 5.03.01-2020": {"Статус": "действует"}}
    auditor.replaced = {}
    auditor.check_norms("x.docx", [(1, "СП 5.03.01-2020")])
    auditor._flush_norms()
    assert auditor.scan.findings == []


def test_unsupported_formats_are_not_scans(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "DB", tmp_path / "missing.sqlite")
    monkeypatch.setattr(engine, "CORPUS_DEFAULT", tmp_path / "corpus")
    (tmp_path / "a.xlsx").write_bytes(b"x")
    (tmp_path / "b.doc").write_bytes(b"x")
    (tmp_path / "c.dwg").write_bytes(b"x")
    (tmp_path / "d.rvt").write_bytes(b"x")

    scan = engine.Auditor(tmp_path).run()
    messages = [f.message for f in scan.findings]
    assert not any("скан без OCR" in m for m in messages)
    assert any(".xlsx" in m and "не проверяется" in m for m in messages)
    assert any(".doc" in m and "не проверяется" in m for m in messages)
    assert scan.unsupported == 2
    assert engine.result_dict(scan)["meta"]["unsupported"] == 2


def test_file_limit_reports_omitted(tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "DB", tmp_path / "missing.sqlite")
    monkeypatch.setattr(engine, "CORPUS_DEFAULT", tmp_path / "corpus")
    monkeypatch.setattr(engine, "MAX_FILES", 2)
    for i in range(3):
        (tmp_path / f"{i}.txt").write_text("x", encoding="utf-8")

    scan = engine.Auditor(tmp_path, include_text=True).run()
    assert scan.files_total == 3
    assert scan.files_scanned == 2
    assert scan.skipped >= 1
    assert scan.limit_omitted == 1
    assert any("предел 2 файлов" in f.message for f in scan.findings)


def test_pdf_limit_reports_truncation(tmp_path, monkeypatch):
    from pypdf import PdfWriter

    monkeypatch.setattr(engine, "DB", tmp_path / "missing.sqlite")
    monkeypatch.setattr(engine, "CORPUS_DEFAULT", tmp_path / "corpus")
    monkeypatch.setattr(engine, "MAX_PDF_PAGES", 2)
    writer = PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=595, height=842)
    writer.write(str(tmp_path / "doc.pdf"))

    scan = engine.Auditor(tmp_path).run()
    assert any("предел" in f.message and "PDF" in f.message for f in scan.findings)
    assert scan.truncated == 1


def test_pdf_exact_limit_is_not_truncated(tmp_path, monkeypatch):
    from pypdf import PdfWriter

    monkeypatch.setattr(engine, "DB", tmp_path / "missing.sqlite")
    monkeypatch.setattr(engine, "CORPUS_DEFAULT", tmp_path / "corpus")
    monkeypatch.setattr(engine, "MAX_PDF_PAGES", 2)
    writer = PdfWriter()
    for _ in range(2):
        writer.add_blank_page(width=595, height=842)
    writer.write(str(tmp_path / "doc.pdf"))

    scan = engine.Auditor(tmp_path).run()
    assert not any("PDF" in f.message and "предел" in f.message for f in scan.findings)
    assert scan.truncated == 0
    assert engine.result_dict(scan)["meta"]["truncated"] == 0


def test_clause_checked_for_active_code(auditor):
    auditor.registry = {"СП 5.03.01-2020": {"Статус": "действует"}}
    auditor.replaced = {}
    auditor.db = object()
    auditor.clause_state = lambda code, clause: "no_clause"

    auditor.check_norms("x.docx", [(1, "СП 5.03.01-2020, п. 99.99.99")])
    assert any(f.category == "цитаты" and "99.99.99" in f.message
               for f in auditor.scan.findings)


def test_clause_not_checked_without_index(auditor):
    auditor.registry = {"СП 5.03.01-2020": {"Статус": "действует"}}
    auditor.replaced = {}

    auditor.check_norms("x.docx", [(1, "СП 5.03.01-2020, п. 99.99.99")])
    assert not any(f.category == "цитаты" for f in auditor.scan.findings)


def test_clause_checked_for_cancelled_code(auditor):
    auditor.registry, auditor.replaced = {}, {}
    auditor.db = object()
    auditor.clause_state = lambda code, clause: "no_clause"

    auditor.check_norms("x.docx", [(1, "СНБ 2.04.02-2000, п. 99.99.99")])
    auditor._flush_norms()
    assert any(f.category == "цитаты" and "99.99.99" in f.message
               for f in auditor.scan.findings)


def _scan(*severities):
    return Scan(root="x", files_scanned=1,
                findings=[Finding(s, "x", "f", None, "m") for s in severities])


def test_result_meta_keeps_corpus_date():
    scan = Scan(root="x", corpus="01.01.2027")
    assert result_dict(scan)["meta"]["corpus"] == "01.01.2027"


def test_score_clean():
    assert result_dict(_scan())["summary"]["score"] == 10.0


def test_score_one_error():
    assert result_dict(_scan("error"))["summary"]["score"] == 9.0


def test_score_error_cap():
    assert result_dict(_scan(*["error"] * 7))["summary"]["score"] == 4.0


def test_score_warn_cap():
    assert result_dict(_scan(*["warn"] * 20))["summary"]["score"] == 7.0


def test_score_info_cap():
    assert result_dict(_scan(*["info"] * 30))["summary"]["score"] == 9.0


@pytest.mark.parametrize("line, expected", [
    ("СП 5.03.01-2020, п. 6.3.4.1а", [("СП 5.03.01-2020", "6.3.4.1а")]),
    ("СП 5.03.01-2020, табл. 5.1", [("СП 5.03.01-2020", "Таблица 5.1")]),
    ("СП 5.03.01-2020, таблица 5.1", [("СП 5.03.01-2020", "Таблица 5.1")]),
    ("СП 5.03.01-2020, прил. Г", [("СП 5.03.01-2020", "Приложение Г")]),
    ("СН 1.03.04-2020, приложение В.2", [("СН 1.03.04-2020", "Приложение В.2")]),
    ("п. 99.45.1 СП 5.03.01-2020", [("СП 5.03.01-2020", "99.45.1")]),
    ("СП 5.03.01-2020, таблица й", []),
])
def test_pair_citations_kinds(line, expected):
    assert pair_citations(line) == expected


def test_build_excerpt_word_boundaries_and_limit():
    prefix = "В соответствии с требованиями действующего законодательства и техническим заданием расчёт конструкций выполнен по "
    target = "СНБ 2.04.02-2000"
    suffix = " с учётом пространственной работы монолитного каркаса здания и неравномерных деформаций основания."
    text = prefix + target + suffix
    start = len(prefix)
    end = start + len(target)

    before, match, after = build_excerpt(text, start, end, max_len=120)
    assert match == target
    full = f"{before}{match}{after}"
    assert len(full) <= 120
    assert before.startswith("…")
    assert after.endswith("…")
    # На стыках с многоточием слова не должны обрываться посередине
    first_word = before[1:].split()[0]
    assert first_word in prefix.split()
    last_word = after[:-1].split()[-1].strip(".,;:")
    assert any(w.strip(".,;:") == last_word for w in suffix.split())


def test_engine_populates_quotes_for_text_checks(auditor):
    auditor.registry, auditor.replaced = {}, {}
    auditor.db = object()
    auditor.clause_state = lambda code, clause: "no_clause"

    pages = [
        (2, "Расчёт выполнен по СНБ 2.04.02-2000, п. 99.99.99 для каркаса.\n"
            "Ведомость отделки: ХХХ.\n"
            "Ограждающие конструкции — по проекту.\n"
            "Разработал: ______"),
    ]
    auditor.check_norms("01-ПЗ.docx", pages)
    auditor._flush_norms()
    auditor.check_placeholders("01-ПЗ.docx", pages)
    auditor.check_signatures("01-ПЗ.docx", pages)
    auditor.check_completeness([])

    by_cat = {}
    for f in auditor.scan.findings:
        by_cat.setdefault(f.category, []).append(f)

    for cat, expected_match in (
        ("нормы", "СНБ 2.04.02-2000"),
        ("цитаты", "СНБ 2.04.02-2000, п. 99.99.99"),
        ("заглушки", "ХХХ"),
        ("подписи", "Разработал"),
    ):
        item = by_cat[cat][0]
        assert item.quote_match == expected_match
        assert item.quote == f"{item.quote_before}{item.quote_match}{item.quote_after}"
        assert expected_match in item.quote
        assert item.quote_file == "01-ПЗ.docx"
        assert item.quote_page == 2

    # Проверка комплектности не привязана к фрагменту текста — выдержка пустая
    comp = by_cat["комплект"][0]
    assert comp.quote == ""
    assert comp.quote_match == ""


