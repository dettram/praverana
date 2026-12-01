"""Бенчмарк точности: формат эталона, правило сопоставления, метрики и сквозной прогон.

Тесты не ходят в сеть и не требуют Word: все проекты — `.md`, реестр — локальный
`data/registry-sample.csv`, индекс пунктов — временная SQLite-заготовка.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import benchmark

ROOT = Path(__file__).resolve().parent.parent
BENCHMARK_DIR = ROOT / "samples" / "benchmark"


def _project_dirs() -> list[Path]:
    return sorted(p for p in BENCHMARK_DIR.iterdir() if p.is_dir())


# --------------------------------------------------------------------------- #
# Формат эталона
# --------------------------------------------------------------------------- #
def test_benchmark_has_10_to_15_projects_with_expected_json():
    dirs = _project_dirs()
    assert 10 <= len(dirs) <= 15
    for pdir in dirs:
        assert (pdir / "expected.json").is_file(), pdir.name


def test_expected_json_schema_and_coverage():
    categories: set[str] = set()
    total = 0
    for pdir in _project_dirs():
        payload = json.loads((pdir / "expected.json").read_text(encoding="utf-8"))
        items = benchmark.validate_expected(payload, source=pdir.name)
        assert payload["project"] == pdir.name
        assert isinstance(payload.get("title"), str) and payload["title"].strip()
        assert isinstance(payload.get("description"), str) and payload["description"].strip()
        for item in items:
            # Ключевая фраза обязательна: иначе «совпадением» станет любое
            # замечание той же категории в том же файле.
            assert item["keyword"].strip(), (pdir.name, item)
            if item["category"] == "комплект":
                assert item["file"] == "—"
            else:
                assert item["file"].endswith(".md"), (pdir.name, item)
            categories.add(item["category"])
        total += len(items)
    assert categories == set(benchmark.CATEGORIES)
    assert total >= 30


def test_benchmark_samples_are_text_only():
    """Сквозной прогон не должен зависеть от Word/PDF/сети."""
    for pdir in _project_dirs():
        for file in pdir.iterdir():
            assert file.suffix.lower() in {".md", ".json"}, file


@pytest.mark.parametrize(
    "payload",
    [
        {"expected": "не список"},
        {"нет_ожиданий": []},
        [],
    ],
)
def test_validate_expected_rejects_bad_root(payload):
    if payload == []:
        assert benchmark.validate_expected(payload) == []
        return
    with pytest.raises(ValueError):
        benchmark.validate_expected(payload)


def test_validate_expected_rejects_bad_items():
    good = {"category": "нормы", "norm": "СП 1.02.03-2021", "file": "01-ПЗ.md", "keyword": "x"}
    with pytest.raises(ValueError):
        benchmark.validate_expected([{**good, "category": "неизвестно"}])
    with pytest.raises(ValueError):
        benchmark.validate_expected([{k: v for k, v in good.items() if k != "norm"}])
    with pytest.raises(ValueError):
        benchmark.validate_expected([{**good, "file": 42}])
    with pytest.raises(ValueError):
        benchmark.validate_expected([{**good, "file": "  "}])


# --------------------------------------------------------------------------- #
# Метрики
# --------------------------------------------------------------------------- #
def test_prf_math():
    m = benchmark._prf(tp=3, fp=1, fn=1)
    assert m["expected"] == 4 and m["found"] == 4
    assert m["precision"] == 0.75
    assert m["recall"] == 0.75
    assert m["f1"] == 0.75


def test_prf_empty_and_zero_cases():
    empty = benchmark._prf(0, 0, 0)
    assert (empty["precision"], empty["recall"], empty["f1"]) == (1.0, 1.0, 1.0)

    missed = benchmark._prf(0, 2, 3)
    assert missed["precision"] == 0.0
    assert missed["recall"] == 0.0
    assert missed["f1"] == 0.0

    silent = benchmark._prf(0, 0, 3)
    assert silent["precision"] == 1.0
    assert silent["recall"] == 0.0


# --------------------------------------------------------------------------- #
# Правило сопоставления
# --------------------------------------------------------------------------- #
def _finding(**kwargs) -> dict:
    base = {"category": "нормы", "norm": "СП 5.03.01-2020", "file": "01-ПЗ", "message": ""}
    base.update(kwargs)
    return base


def test_matching_is_case_insensitive_and_extension_agnostic():
    exp = {
        "category": "нормы",
        "norm": "сп 5.03.01-2020",
        "file": "01-пз.md",
        "keyword": "",
    }
    assert benchmark._finding_matches(exp, _finding())


def test_matching_accepts_files_list_and_quote_file():
    exp = {"category": "нормы", "norm": "СН 1.03.04-2020", "file": "02-АР.md", "keyword": ""}
    finding = _finding(
        norm="СН 1.03.04-2020",
        file="01-ПЗ и ещё 1…",
        files=["01-ПЗ", "02-АР"],
        quote_file="02-АР.md",
    )
    assert benchmark._finding_matches(exp, finding)


def test_matching_completeness_uses_dash():
    exp = {"category": "комплект", "norm": "", "file": "—", "keyword": "ПОС"}
    finding = {
        "category": "комплект",
        "norm": "",
        "file": "—",
        "message": "в папке не найдены разделы: ПОС",
    }
    assert benchmark._finding_matches(exp, finding)
    assert not benchmark._finding_matches(exp, _finding(category="комплект", norm="СП 1"))


def test_matching_norm_with_clause_and_keyword():
    exp = {
        "category": "цитаты",
        "norm": "СП 5.03.01-2020, 99.45.1",
        "file": "03-КР.md",
        "keyword": "99.45.1",
    }
    finding = {
        "category": "цитаты",
        "norm": "СП 5.03.01-2020, 99.45.1",
        "file": "03-КР.md",
        "message": "ссылка «99.45.1» не найдена в тексте СП 5.03.01-2020",
    }
    assert benchmark._finding_matches(exp, finding)
    assert not benchmark._finding_matches({**exp, "keyword": "77.77"}, finding)


def test_matching_rejects_wrong_category_or_file():
    exp = {
        "category": "нормы",
        "norm": "СП 5.03.01-2020",
        "file": "01-ПЗ.md",
        "keyword": "",
    }
    assert not benchmark._finding_matches(exp, _finding(category="цитаты"))
    assert not benchmark._finding_matches(exp, _finding(file="02-АР"))


def test_matching_is_one_to_one():
    exp = {"category": "нормы", "norm": "СТБ 2331-2015", "file": "01-ПЗ.md", "keyword": ""}
    findings = [_finding(norm="СТБ 2331-2015", file="01-ПЗ")]
    matched: set[int] = set()
    pairs = 0
    for item in (exp, dict(exp)):
        for idx, finding in enumerate(findings):
            if idx in matched:
                continue
            if benchmark._finding_matches(item, finding):
                matched.add(idx)
                pairs += 1
                break
    assert pairs == 1


# --------------------------------------------------------------------------- #
# Сквозной прогон движка (без сети и Word)
# --------------------------------------------------------------------------- #
def _write_project(root: Path, name: str, docs: dict[str, str], expected: list[dict]) -> None:
    pdir = root / name
    pdir.mkdir(parents=True)
    for filename, text in docs.items():
        (pdir / filename).write_text(text, encoding="utf-8")
    payload = {"project": name, "title": name, "description": name, "expected": expected}
    (pdir / "expected.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def test_run_benchmark_end_to_end_offline(tmp_path):
    """Настоящий engine.audit по .md: отменённая норма находится без сети и Word."""
    root = tmp_path / "benchmark"
    root.mkdir()
    _write_project(
        root,
        "02-cancelled",
        {"01-ПЗ.md": "# ПЗ\n\nКласс сложности определён по СТБ 2331-2015.\n"},
        [
            {
                "category": "нормы",
                "norm": "СТБ 2331-2015",
                "file": "01-ПЗ.md",
                "keyword": "СН 3.02.07-2020",
            }
        ],
    )

    report = benchmark.run_benchmark(root)

    assert report["projects_count"] == 1
    assert report["overall"]["tp"] == 1
    assert report["overall"]["fn"] == 0
    project = report["projects"][0]
    # Комплектность в мини-проекте честно попадает в FP и не прячется.
    assert project["found"] == project["tp"] + project["fp"]
    assert len(project["false_positives"]) == project["fp"]


def test_run_benchmark_counts_tp_fp_fn(tmp_path, monkeypatch):
    """Оркестрация: TP/FP/FN считаются по сопоставлению, а не по числу находок."""
    import engine

    root = tmp_path / "benchmark"
    root.mkdir()
    expected_norm = {
        "category": "нормы",
        "norm": "СТБ 2331-2015",
        "file": "01-ПЗ.md",
        "keyword": "",
    }
    expected_quote = {
        "category": "цитаты",
        "norm": "СП 5.03.01-2020, 99.45.1",
        "file": "01-ПЗ.md",
        "keyword": "99.45.1",
    }
    expected_missing = {
        "category": "заглушки",
        "norm": "",
        "file": "01-ПЗ.md",
        "keyword": "ХХХ",
    }
    _write_project(root, "a", {"01-ПЗ.md": "x"}, [expected_norm, expected_quote])
    _write_project(root, "b", {"01-ПЗ.md": "x"}, [expected_missing])

    def finding(category, norm, message):
        return {
            "category": category,
            "norm": norm,
            "file": "01-ПЗ.md",
            "message": message,
            "files": [],
        }

    def fake_audit(path, include_text=False):
        if path.name == "a":
            findings = [
                finding("нормы", "СТБ 2331-2015", "СТБ 2331-2015 → СН 3.02.07-2020"),
                finding("цитаты", "СП 5.03.01-2020, 99.45.1", "ссылка «99.45.1» не найдена"),
                finding("нормы", "СП 9.99.99-2024", "нет в реестре"),
            ]
        else:
            findings = []
        return {"findings": findings, "meta": {"files_scanned": 1}, "summary": {"score": 10.0}}

    monkeypatch.setattr(engine, "audit", fake_audit)
    report = benchmark.run_benchmark(root)

    overall = report["overall"]
    assert (overall["tp"], overall["fp"], overall["fn"]) == (2, 1, 1)
    assert overall["precision"] == round(2 / 3, 4)
    assert overall["recall"] == round(2 / 3, 4)
    assert report["by_category"]["нормы"]["fp"] == 1
    assert report["by_category"]["заглушки"]["fn"] == 1



def test_full_benchmark_report_is_consistent_and_deterministic():
    first = benchmark.run_benchmark()
    second = benchmark.run_benchmark()
    assert first == second

    dirs = _project_dirs()
    assert first["projects_count"] == len(dirs)

    overall = first["overall"]
    assert overall["found"] == overall["tp"] + overall["fp"]
    assert overall["expected"] == overall["tp"] + overall["fn"]

    by_cat = first["by_category"]
    assert set(by_cat) == set(benchmark.CATEGORIES)
    assert sum(m["tp"] for m in by_cat.values()) == overall["tp"]
    assert sum(m["fp"] for m in by_cat.values()) == overall["fp"]
    assert sum(m["fn"] for m in by_cat.values()) == overall["fn"]

    for metrics in [overall, *by_cat.values(), *first["projects"]]:
        tp, fp, fn = metrics["tp"], metrics["fp"], metrics["fn"]
        precision = tp / (tp + fp) if tp + fp else 1.0
        recall = tp / (tp + fn) if tp + fn else 1.0
        assert metrics["precision"] == round(precision, 4)
        assert metrics["recall"] == round(recall, 4)

    markdown = benchmark.format_markdown(first)
    assert "## Метрики по категориям проверок" in markdown
    assert "**Всего**" in markdown
    json.dumps(first, ensure_ascii=False)  # сериализуется без ошибок
