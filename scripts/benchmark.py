"""Бенчмарк точности проверок движка аудита на эталонных проектах (`samples/benchmark/`).

Запуск одной командой:
  uv run --locked python scripts/benchmark.py
  uv run --locked python scripts/benchmark.py --json
  uv run --locked python scripts/benchmark.py --out docs/benchmark-result.json

Методика сопоставления (matching):
  Для каждого синтетического проекта из `samples/benchmark/<id>/` вызывается
  `engine.audit(project_dir, include_text=True)` в детерминированном офлайн-окружении
  (реестр `data/registry-sample.csv` + `data/registry-extra.csv` и фиксированный
  SQLite-индекс пунктов норм без зависимости от внешних папок и сети).

  Каждое найденное движком замечание (`Finding`) сопоставляется со списком ожидаемых
  замечаний из `expected.json` по четырём признакам (жадное бипартитное сопоставление 1-к-1):
    1. `category` — точное совпадение категории (`нормы`, `цитаты`, `комплект`,
       `ПОС/ППР`, `заглушки`, `подписи`).
    2. `norm` — канонический шифр нормы (или «шифр, пункт» для категории `цитаты`).
       Если в эталоне `norm` пустой (`""`), поле нормы у найденного замечания также
       должно быть пустым.
    3. `file` — относительное имя файла без учёта регистра и расширения (так как
       свёртка норм `_flush_norms` хранит имена файлов без расширения в `file`/`files`,
       а общепроектные замечания комплектности имеют `file == "—"`). Учитываются
       также элементы `files[]` и `quote_file`.
    4. `keyword` — если в эталоне задана ключевая фраза (например, шифр замены, номер
       отсутствующего блока ПОС/ППР, текст заглушки или роль в листе подписей), она
       проверяется без учёта регистра на вхождение в `message`, `replacement`,
       `quote_match`, `quote` или `norm` найденного замечания.

  Итоги сопоставления:
    - TP (True Positive)  — ожидаемое замечание найдено движком (совпала пара 1-к-1);
    - FP (False Positive) — лишнее срабатывание движка, которого нет в `expected.json`;
    - FN (False Negative) — ожидаемое замечание из `expected.json`, пропущенное движком;
    - Precision = TP / (TP + FP), Recall = TP / (TP + FN),
      F1 = 2 * Precision * Recall / (Precision + Recall).

  Соглашения о краевых случаях:
    - если движок ничего не нашёл и ничего не ожидалось (эталонный проект без
      дефектов), Precision и Recall считаются равными 1.0: ложных срабатываний нет
      и пропусков нет; F1 в этом случае тоже 1.0;
    - если TP = 0 при непустом эталоне, Recall = 0.0, F1 = 0.0;
    - сопоставление жадное: ожидаемые замечания перебираются в порядке файла
      `expected.json`, каждое найденное замечание используется не более одного раза.
      Поэтому в эталоне одно aggregate-замечание движка (например, список
      отсутствующих разделов ПОС) описывается одной записью с общей ключевой фразой.

  Эталон (`expected.json`) задаётся ДО прогона и не подгоняется под вывод движка:
  ложные срабатывания и пропуски фиксируются как есть и попадают в отчёт.
"""
from __future__ import annotations

import argparse
import importlib
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _folder in (ROOT / "app", ROOT / "scripts"):
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))

from common import norm_code  # noqa: E402

CATEGORIES: tuple[str, ...] = (
    "нормы",
    "цитаты",
    "комплект",
    "ПОС/ППР",
    "заглушки",
    "подписи",
)

BENCHMARK_DIR = ROOT / "samples" / "benchmark"

_INDEX_SCHEMA = """
CREATE TABLE docs(id INTEGER PRIMARY KEY, rel TEXT, code TEXT, status TEXT);
CREATE TABLE clauses(doc_id INTEGER, code TEXT, clause TEXT, page INTEGER, title TEXT);
CREATE TABLE chunks(doc_id INTEGER, page INTEGER, text TEXT);
"""

_INDEXED_NORMS: tuple[tuple[int, str, tuple[str, ...]], ...] = (
    (1, "СП 5.03.01-2020", ("6.3.4.1", "6.3.4.1а", "Таблица 5.1", "Приложение Г")),
    (2, "СН 1.03.04-2020", ("7.7", "Приложение В", "Приложение В.2", "Приложение Г")),
    (3, "СН 2.01.04-2025", ("5.1", "5.2")),
    (4, "СН 2.02.05-2020", ("7.1.1", "Приложение А")),
    (5, "СП 5.04.01-2021", ("8.1.1", "Таблица 6.1")),
)


def _build_fixture(tmp_root: Path, registry_csv: Path | None = None) -> tuple[Path, Path]:
    corpus_dir = tmp_root / "corpus"
    corpus_dir.mkdir(parents=True, exist_ok=True)
    sample_csv = registry_csv or ROOT / "data" / "registry-sample.csv"
    if not sample_csv.exists():
        # Без реестра все шифры станут «нет в реестре», и метрики будут ложными.
        raise FileNotFoundError(f"нет реестра для бенчмарка: {sample_csv}")
    shutil.copyfile(sample_csv, corpus_dir / "02-Реестр.csv")

    db_path = tmp_root / "index.sqlite"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(_INDEX_SCHEMA)
        for doc_id, code, clauses in _INDEXED_NORMS:
            conn.execute(
                "INSERT INTO docs VALUES(?, ?, ?, 'ok')",
                (doc_id, f"{code}.pdf", code),
            )
            for idx, cl in enumerate(clauses, start=1):
                conn.execute(
                    "INSERT INTO clauses VALUES(?, ?, ?, ?, ?)",
                    (doc_id, code, cl, idx, f"Пункт {cl} ({code})"),
                )
            conn.execute(
                "INSERT INTO chunks VALUES(?, 1, ?)",
                (doc_id, f"Текст нормы {code}: " + "; ".join(clauses)),
            )
        conn.commit()
    finally:
        conn.close()
    return corpus_dir, db_path


def _stem_file(name: str) -> str:
    clean_name = (name or "").strip().replace("\\", "/")
    if clean_name in ("", "—", "-"):
        return "—"
    base = clean_name.rsplit("/", 1)[-1]
    return base.rsplit(".", 1)[0].lower()


def _norm_key(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if "," in val:
        code_part, rest = val.split(",", 1)
        return f"{norm_code(code_part)}, {rest.strip().lower()}"
    return norm_code(val)


def _file_matches(exp_file: str, finding: dict) -> bool:
    target = _stem_file(exp_file)
    if target == "—":
        return _stem_file(finding.get("file", "")) == "—"
    candidates = {_stem_file(finding.get("file", ""))}
    for item in finding.get("files") or []:
        candidates.add(_stem_file(item))
    if finding.get("quote_file"):
        candidates.add(_stem_file(finding["quote_file"]))
    return target in candidates


def _norm_matches(exp_norm: str, finding: dict) -> bool:
    want = _norm_key(exp_norm)
    got = _norm_key(finding.get("norm", ""))
    if not want:
        return got == ""
    return want == got


def _keyword_matches(keyword: str, finding: dict) -> bool:
    kw = (keyword or "").strip().lower()
    if not kw:
        return True
    haystack = " ".join(
        str(finding.get(field) or "")
        for field in ("message", "replacement", "quote_match", "norm", "quote")
    ).lower()
    return kw in haystack


def _finding_matches(exp: dict, finding: dict) -> bool:
    if exp.get("category") != finding.get("category"):
        return False
    if not _norm_matches(exp.get("norm", ""), finding):
        return False
    if not _file_matches(exp.get("file", ""), finding):
        return False
    return _keyword_matches(exp.get("keyword", ""), finding)


def validate_expected(payload: dict | list, source: str = "expected.json") -> list[dict]:
    """Проверяет схему expected.json и возвращает список ожидаемых замечаний."""
    if isinstance(payload, dict):
        if "expected" not in payload or not isinstance(payload["expected"], list):
            raise ValueError(f"{source}: отсутствует список 'expected'")
        items = payload["expected"]
    elif isinstance(payload, list):
        items = payload
    else:
        raise ValueError(f"{source}: корень должен быть объектом или списком")

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"{source}[{idx}]: элемент должен быть объектом")
        for req in ("category", "norm", "file", "keyword"):
            if req not in item or not isinstance(item[req], str):
                raise ValueError(f"{source}[{idx}]: поле '{req}' должно быть строкой")
        if item["category"] not in CATEGORIES:
            raise ValueError(f"{source}[{idx}]: неизвестная категория '{item['category']}'")
        if not item["file"].strip():
            raise ValueError(f"{source}[{idx}]: поле 'file' не может быть пустым")
    return items


def _prf(tp: int, fp: int, fn: int) -> dict[str, int | float]:
    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "expected": tp + fn,
        "found": tp + fp,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
    }


def run_benchmark(root: Path = BENCHMARK_DIR) -> dict:
    """Прогоняет `engine.audit` по всем проектам в `root` и считает метрики."""
    engine = importlib.import_module("engine")
    project_dirs = sorted(
        p for p in Path(root).iterdir()
        if p.is_dir() and (p / "expected.json").exists()
    )
    if not project_dirs:
        raise ValueError(f"В папке {root} не найдено проектов с expected.json")

    cat_counts: dict[str, dict[str, int]] = {
        cat: {"tp": 0, "fp": 0, "fn": 0} for cat in CATEGORIES
    }
    total_counts = {"tp": 0, "fp": 0, "fn": 0}
    projects_report: list[dict] = []

    orig_db = getattr(engine, "DB", None)
    orig_corpus = getattr(engine, "CORPUS_DEFAULT", None)
    with tempfile.TemporaryDirectory() as tmp:
        custom_registry = Path(root) / "registry.csv"
        corpus_dir, db_path = _build_fixture(
            Path(tmp), custom_registry if custom_registry.exists() else None)
        engine.DB = db_path
        engine.CORPUS_DEFAULT = corpus_dir
        try:
            for pdir in project_dirs:
                exp_path = pdir / "expected.json"
                raw_payload = json.loads(exp_path.read_text(encoding="utf-8"))
                expected = validate_expected(raw_payload, source=str(exp_path))
                title = (
                    raw_payload.get("title", pdir.name)
                    if isinstance(raw_payload, dict)
                    else pdir.name
                )

                audit_res = engine.audit(pdir, include_text=True)
                findings: list[dict] = audit_res.get("findings", [])

                matched_exp: set[int] = set()
                matched_act: set[int] = set()
                tp_items: list[dict] = []

                for e_idx, exp_item in enumerate(expected):
                    for a_idx, act_item in enumerate(findings):
                        if a_idx in matched_act:
                            continue
                        if _finding_matches(exp_item, act_item):
                            matched_exp.add(e_idx)
                            matched_act.add(a_idx)
                            tp_items.append({"expected": exp_item, "actual": act_item})
                            cat_counts[exp_item["category"]]["tp"] += 1
                            total_counts["tp"] += 1
                            break

                fn_items: list[dict] = []
                for e_idx, exp_item in enumerate(expected):
                    if e_idx not in matched_exp:
                        fn_items.append(exp_item)
                        cat_counts[exp_item["category"]]["fn"] += 1
                        total_counts["fn"] += 1

                fp_items: list[dict] = []
                for a_idx, act_item in enumerate(findings):
                    if a_idx not in matched_act:
                        fp_items.append(act_item)
                        total_counts["fp"] += 1
                        cat = act_item.get("category", "")
                        if cat in cat_counts:
                            cat_counts[cat]["fp"] += 1

                p_metrics = _prf(len(tp_items), len(fp_items), len(fn_items))
                projects_report.append({
                    "project": pdir.name,
                    "title": title,
                    "files_scanned": audit_res["meta"]["files_scanned"],
                    "score": audit_res["summary"]["score"],
                    **p_metrics,
                    "false_positives": [
                        {
                            "category": f.get("category", ""),
                            "norm": f.get("norm", ""),
                            "file": f.get("file", ""),
                            "message": f.get("message", ""),
                        }
                        for f in fp_items
                    ],
                    "false_negatives": fn_items,
                })
        finally:
            engine.DB = orig_db
            engine.CORPUS_DEFAULT = orig_corpus

    by_category: dict[str, dict] = {}
    for cat in CATEGORIES:
        c = cat_counts[cat]
        by_category[cat] = _prf(c["tp"], c["fp"], c["fn"])

    overall = _prf(total_counts["tp"], total_counts["fp"], total_counts["fn"])
    return {
        "projects_count": len(projects_report),
        "overall": overall,
        "by_category": by_category,
        "projects": projects_report,
    }


def format_markdown(report: dict) -> str:
    """Форматирует отчёт бенчмарка в Markdown."""
    ov = report["overall"]
    lines = [
        "# Результаты бенчмарка точности (`samples/benchmark/`)",
        "",
        f"- Проектов в выборке: **{report['projects_count']}**",
        f"- Эталонных замечаний (Expected): **{ov['expected']}**",
        f"- Найдено движком (Found): **{ov['found']}**",
        f"- Совпало (TP): **{ov['tp']}** · Ложные срабатывания (FP): **{ov['fp']}** · "
        f"Пропуски (FN): **{ov['fn']}**",
        f"- Итоговые метрики: **Precision = {ov['precision'] * 100:.1f}%**, "
        f"**Recall = {ov['recall'] * 100:.1f}%**, **F1 = {ov['f1'] * 100:.1f}%**",
        "",
        "## Метрики по категориям проверок",
        "",
        "| Категория | Эталон | Найдено | TP | FP | FN | Precision | Recall | F1 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for cat in CATEGORIES:
        m = report["by_category"][cat]
        lines.append(
            f"| {cat} | {m['expected']} | {m['found']} | {m['tp']} | {m['fp']} | {m['fn']} | "
            f"{m['precision'] * 100:.1f}% | {m['recall'] * 100:.1f}% | {m['f1'] * 100:.1f}% |"
        )
    lines.append(
        f"| **Всего** | **{ov['expected']}** | **{ov['found']}** | **{ov['tp']}** | "
        f"**{ov['fp']}** | **{ov['fn']}** | **{ov['precision'] * 100:.1f}%** | "
        f"**{ov['recall'] * 100:.1f}%** | **{ov['f1'] * 100:.1f}%** |"
    )

    lines += [
        "",
        "## Разрез по проектам",
        "",
        "| Проект | Файлов | Эталон | Найдено | TP | FP | FN | Precision | Recall | F1 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for p in report["projects"]:
        lines.append(
            f"| `{p['project']}` | {p['files_scanned']} | {p['expected']} | {p['found']} | "
            f"{p['tp']} | {p['fp']} | {p['fn']} | {p['precision'] * 100:.1f}% | "
            f"{p['recall'] * 100:.1f}% | {p['f1'] * 100:.1f}% |"
        )

    discrepancies: list[str] = []
    for p in report["projects"]:
        for fp in p["false_positives"]:
            discrepancies.append(
                f"- **FP** `{p['project']}` (`{fp['file']}`, категория `{fp['category']}`): "
                f"{fp['message']}"
            )
        for fn in p["false_negatives"]:
            norm_part = f" [{fn['norm']}]" if fn["norm"] else ""
            discrepancies.append(
                f"- **FN** `{p['project']}` (`{fn['file']}`, категория "
                f"`{fn['category']}`{norm_part}): ожидался ключ «{fn['keyword']}»"
            )
    if discrepancies:
        lines += ["", "## Зафиксированные расхождения (FP и FN)", ""] + discrepancies
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Замер precision/recall/F1 движка аудита по категориям"
    )
    ap.add_argument("--path", default=str(BENCHMARK_DIR), help="папка с эталонными проектами")
    ap.add_argument("--json", action="store_true", help="печатать результат в формате JSON")
    ap.add_argument("--out", default="", help="записать JSON или Markdown в файл")
    ap.add_argument("--min-precision", type=float, default=0.0,
                    help="минимальный precision, %% (0 = не проверять)")
    ap.add_argument("--min-recall", type=float, default=0.0,
                    help="минимальный recall, %% (0 = не проверять)")
    args = ap.parse_args()

    report = run_benchmark(Path(args.path))
    overall = report["overall"]
    failed = False
    if args.min_precision and overall["precision"] * 100 < args.min_precision:
        print(f"GATE FAIL: precision {overall['precision']*100:.1f}% < {args.min_precision:.0f}%")
        failed = True
    if args.min_recall and overall["recall"] * 100 < args.min_recall:
        print(f"GATE FAIL: recall {overall['recall']*100:.1f}% < {args.min_recall:.0f}%")
        failed = True
    output = (
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.json
        else format_markdown(report)
    )
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(output, encoding="utf-8")
    sys.stdout.buffer.write(output.encode("utf-8"))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
