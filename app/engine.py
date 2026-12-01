"""Движок аудита папки проекта: файлы → замечания со ссылкой на норму.

  uv run --with python-docx --with pypdf python app/engine.py --path "<папка проекта>" --out result.json

Проверки детерминированные, без модели:
  1. нормы       — шифр из текста сверяется с реестром (отменён / не подтверждён / нет в реестре);
  2. цитаты      — «шифр … п. X» проверяется по индексу фонда (пункт существует, страница);
  3. комплект    — наличие основных разделов проекта по именам файлов;
  4. ПОС/ППР     — состав по приложениям Г и В СН 1.03.04-2020;
  5. заглушки    — «по проекту», «ХХХ», «___», «заполнить» в текстовых документах;
  6. подписи     — пустые строки подписи в листах согласования (эвристика).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

import sys

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from clause import clause_status, docs_for_code  # noqa: E402
from composition import missing_blocks  # noqa: E402
from common import (CODE_RE, CORPUS_DEFAULT, CURATED_OUTDATED, clean,  # noqa: E402
                    extract_citations, norm_code, read_text, status_of)
from norm_check import classify, load_registry, registry_date, replacement_hint  # noqa: E402

DB = Path(os.environ.get("STROY_AUDIT_DB", Path.home() / ".stroy-audit" / "index.sqlite"))
SKILL = Path(__file__).resolve().parent.parent
COMPOSITION = SKILL / "data" / "pos-ppr.json"

TEXT_EXT = {".md", ".txt", ".csv"}
DOC_EXT = {".docx", ".pdf", ".xlsx", ".doc"}
UNSUPPORTED_EXT = {".xlsx", ".doc"}
SKIP_EXT = {".dwg", ".rvt", ".rfa", ".ifc", ".png", ".jpg", ".jpeg", ".tif", ".tiff",
            ".zip", ".rar", ".7z", ".exe", ".lnk", ".bak", ".tmp"}
MAX_FILES = 600
MAX_PDF_PAGES = 80

CITATION_RE = re.compile(
    r"(?<![\w.])(?P<kind>п(?:ункт[аеу]?|\.)?|табл(?:иц[аеуы]?|\.)?|прил(?:ожени[еяи]|\.))"
    r"\s*№?\s*(?P<num>\d{1,2}(?:\.\d{1,3}){0,4}[а-яёa-z]?|[А-ЯЁA-Z](?:\.\d{1,2})?)(?![\w])",
    re.IGNORECASE,
)
PLACEHOLDER_RE = re.compile(r"(ХХХ|___|\bзаполнить\b|\bне заполнено\b|\[вставить)", re.IGNORECASE)
SOFT_PLACEHOLDER_RE = re.compile(r"(по проекту|уточнить по проекту)", re.IGNORECASE)
SIGNATURE_RE = re.compile(
    r"^\s*(?:[-–—•]\s*|\d{1,2}[.)]\s*)?"
    r"(ГИП\b|главн\w*\s+инженер\w*(?:\s+проекта)?|нормоконтрол\w*|"
    r"разработал\w*|проверил\w*|утвержда\w*|согласовал\w*)",
    re.IGNORECASE,
)
SIGNATURE_EMPTY_RE = re.compile(r"^[\s:.\-_–—]*$|___|заполнить", re.IGNORECASE)
SIGNATURE_NAME_RE = re.compile(r"[А-Яа-яЁёA-Za-z]{2,}")
SHORT_CODE_RE = re.compile(r"^(СН|СП|ГОСТ|СТБ|ТКП)\s*\d{1,2}$")


def clause_key(kind: str, num: str) -> str:
    """Ключ ссылки в том же виде, в каком его хранит индекс (`build_clauses.py`):
    «6.3.4.1а» для пункта, «Таблица 5.1» и «Приложение Г» для таблиц и приложений."""
    low = kind.lower()
    if low.startswith("табл"):
        return f"Таблица {num}"
    if low.startswith("прил"):
        return f"Приложение {num.upper()}"
    return num.lower()


def pair_citations(line: str) -> list[tuple[str, str]]:
    """Пары «шифр — ссылка» внутри строки. Ссылка относится к ближайшему
    предшествующему шифру (до 80 знаков); если перед ней шифра нет — к ближайшему
    следующему, чтобы работал порядок «п. 6.3.4.1 СП 5.03.01-2020»."""
    codes = [(m.start(), norm_code(m.group(0))) for m in CODE_RE.finditer(line)]
    out: list[tuple[str, str]] = []
    for m in CITATION_RE.finditer(line):
        kind, num = m.group("kind"), m.group("num")
        low = kind.lower()
        is_point = low.startswith("п") and not low.startswith("прил")
        # «п. 7» — слишком короткая ссылка, чтобы что-то утверждать о её наличии.
        if is_point and len(num.split(".")) < 2:
            continue
        if low.startswith("табл") and not re.search(r"\d", num):
            continue          # «таблица й» — не ссылка; буква допустима только у приложений
        clause = clause_key(kind, num)
        prev = [c for c in codes if c[0] < m.start() and m.start() - c[0] <= 80]
        if prev:
            code = prev[-1][1]
        else:
            nxt = [c for c in codes if c[0] >= m.end() and c[0] - m.end() <= 80]
            if not nxt:
                continue
            code = nxt[0][1]
        if num in code:             # «СП 5.04.01-2021» — это шифр, а не пункт
            continue
        out.append((code, clause))
    return out


def build_excerpt(text: str, start: int, end: int, max_len: int = 200) -> tuple[str, str, str]:
    """Вырезает контекст (before, match, after) вокруг [start, end) в пределах строки
    длиной до max_len знаков с обрезкой по границам слов."""
    if not text or start < 0 or end <= start or start >= len(text):
        return "", "", ""
    end = min(end, len(text))
    line_start = text.rfind("\n", 0, start)
    line_start = 0 if line_start == -1 else line_start + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end == -1 else line_end

    raw_line = text[line_start:line_end]
    m_start = start - line_start
    m_end = end - line_start

    raw_before = re.sub(r"\s+", " ", raw_line[:m_start]).lstrip()
    match = re.sub(r"\s+", " ", raw_line[m_start:m_end]).strip()
    raw_after = re.sub(r"\s+", " ", raw_line[m_end:]).rstrip()
    if not match:
        return "", "", ""
    if len(match) >= max_len:
        return "", match[:max_len - 1].rstrip() + "…", ""
    if len(raw_before) + len(match) + len(raw_after) <= max_len:
        return raw_before, match, raw_after

    budget = max(16, max_len - len(match) - 2)
    half = budget // 2
    if len(raw_before) <= half:
        left_limit = len(raw_before)
        right_limit = budget - left_limit
    elif len(raw_after) <= budget - half:
        right_limit = len(raw_after)
        left_limit = budget - right_limit
    else:
        left_limit = half
        right_limit = budget - half

    if len(raw_before) > left_limit:
        tail = raw_before[-left_limit:]
        if not raw_before[-left_limit - 1].isspace():
            sp = tail.find(" ")
            if 0 <= sp < len(tail) - 1:
                tail = tail[sp + 1:]
        before = "…" + tail.lstrip()
    else:
        before = raw_before

    if len(raw_after) > right_limit:
        head = raw_after[:right_limit]
        if not raw_after[right_limit].isspace():
            sp = head.rfind(" ")
            if sp > 0:
                head = head[:sp]
        after = head.rstrip(" ,;:-–—") + "…"
    else:
        after = raw_after

    return before, match, after


def _code_excerpt(text: str, code: str, max_len: int = 200) -> tuple[str, str, str]:
    cleaned = clean(text)
    for m in CODE_RE.finditer(cleaned):
        if norm_code(m.group(0)) == code:
            return build_excerpt(cleaned, m.start(), m.end(), max_len=max_len)
    return "", "", ""


def _clause_excerpt(text: str, code: str, clause: str, max_len: int = 200) -> tuple[str, str, str]:
    for line in clean(text).splitlines():
        codes = [(m.start(), m.end(), norm_code(m.group(0))) for m in CODE_RE.finditer(line)]
        for m in CITATION_RE.finditer(line):
            kind, num = m.group("kind"), m.group("num")
            if clause_key(kind, num) != clause:
                continue
            prev = [c for c in codes if c[0] < m.start() and m.start() - c[0] <= 80]
            if not prev or prev[-1][2] != code:
                continue
            c_start = prev[-1][0]
            span_start = c_start if m.end() - c_start <= 60 else m.start()
            return build_excerpt(line, span_start, m.end(), max_len=max_len)
    return _code_excerpt(text, code, max_len=max_len)


@dataclass
class Finding:
    severity: str          # error | warn | info
    category: str          # нормы | цитаты | комплект | ПОС/ППР | заглушки | подписи
    file: str
    page: int | None
    message: str
    norm: str = ""
    action: str = ""
    files: list[str] = field(default_factory=list)   # все файлы, если замечание свёрнуто
    replacement: str = ""                            # «СП … (с дата)» — чем заменена норма
    quote: str = ""                                  # выдержка из документа с контекстом
    quote_before: str = ""                           # контекст до проблемного фрагмента
    quote_match: str = ""                            # проблемный фрагмент (для подсветки)
    quote_after: str = ""                            # контекст после проблемного фрагмента
    quote_file: str = ""                             # файл, из которого взята выдержка
    quote_page: int | None = None                    # страница или фрагмент выдержки


@dataclass
class Scan:
    root: str
    corpus: str = ""
    files_total: int = 0
    files_scanned: int = 0
    skipped: int = 0
    unsupported: int = 0
    limit_omitted: int = 0
    truncated: int = 0
    show_path: bool = False
    size_mb: float = 0.0
    duration_s: float = 0.0
    findings: list[Finding] = field(default_factory=list)
    documents: list[dict] = field(default_factory=list)
    norms: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
#  извлечение текста
# --------------------------------------------------------------------------- #
def docx_text(path: Path) -> list[tuple[int, str]]:
    from docx import Document

    doc = Document(str(path))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    text = "\n".join(parts)
    # docx не имеет страниц: считаем «страницей» блок по 3 000 знаков
    if not text.strip():
        return []
    size = 3000
    return [(i // size + 1, text[i:i + size]) for i in range(0, len(text), size)]


def pdf_pages_total(path: Path) -> int:
    from pypdf import PdfReader

    return len(PdfReader(str(path)).pages)


def pdf_text(path: Path) -> list[tuple[int, str]]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    out = []
    for i, page in enumerate(reader.pages[:MAX_PDF_PAGES], start=1):
        try:
            out.append((i, page.extract_text() or ""))
        except Exception:  # битый слой — не роняем аудит
            out.append((i, ""))
    return out


def file_text(path: Path) -> list[tuple[int, str]]:
    ext = path.suffix.lower()
    if ext in TEXT_EXT:
        return [(1, read_text(path))]
    if ext == ".docx":
        return docx_text(path)
    if ext == ".pdf":
        return pdf_text(path)
    return []


# --------------------------------------------------------------------------- #
#  проверки
# --------------------------------------------------------------------------- #
class Auditor:
    def __init__(self, root: Path, include_text: bool = False, show_path: bool = False) -> None:
        self.root = root
        self.include_text = include_text
        self.show_path = show_path
        self.scan = Scan(root=str(root), show_path=show_path)
        self.registry, self.replaced = load_registry(Path(CORPUS_DEFAULT))
        self.scan.corpus = registry_date(Path(CORPUS_DEFAULT))
        self.db = sqlite3.connect(str(DB)) if DB.exists() else None
        self._clause_cache: dict[tuple[str, str], str] = {}
        self.composition = (json.loads(COMPOSITION.read_text(encoding="utf-8"))
                            if COMPOSITION.exists() else {"pos": [], "ppr": []})
        self._seen: set[tuple] = set()
        self.norm_hits: dict[str, dict] = {}
        self.norms: dict[str, dict] = {}

    # -- helpers ----------------------------------------------------------- #
    def add(self, f: Finding) -> None:
        # Шифр входит в ключ: в одном файле две разные нормы дают одинаковый текст
        # замечания («нет в реестре»), и без norm второе молча терялось.
        key = (f.severity, f.category, f.file, f.page, f.norm, f.message)
        if key in self._seen:
            return
        self._seen.add(key)
        self.scan.findings.append(f)

    def clause_state(self, code: str, clause: str) -> str:
        """ok | no_text | no_clause | unknown — «нет пункта» и «нет текста» не смешиваем."""
        key = (code, clause)
        if key in self._clause_cache:
            return self._clause_cache[key]
        state = "unknown"
        if self.db is not None:
            try:
                state, _ = clause_status(self.db, code, clause, limit=1)
            except Exception:
                state = "unknown"
        self._clause_cache[key] = state
        return state

    def _norm_passport(self, code: str) -> dict:
        """Паспорт нормы: статус в реестре, замена, изменение, источник, есть ли текст."""
        row = self.registry.get(code)
        new_row = self.replaced.get(code)
        changed = ""
        if row is not None:
            status = status_of(row) or "статус не указан"
            source = row.get("Источник", "")
            low = status.lower()
            replaced = (not low.startswith("действ")) and any(
                mark in low for mark in ("замен", "не действ", "отмен", "не применя"))
            hint = replacement_hint(code, row) if replaced else ""
            hint = hint or CURATED_OUTDATED.get(code, ("", ""))[0]
            for key, value in row.items():
                if key.startswith("Последнее измен"):
                    changed = value or ""
                    break
        elif new_row is not None:
            status = "заменён (по реестру)"
            source = new_row.get("Источник", "")
            hint = replacement_hint(code, new_row)
        else:
            status, source = "нет в реестре", ""
            hint = CURATED_OUTDATED.get(code, ("", ""))[0]
        full = False
        if self.db is not None:
            try:
                full = bool(docs_for_code(self.db, code))
            except Exception:  # noqa: BLE001
                full = False
        return {
            "code": code,
            "status": status,
            "replacement": hint,
            "changed": changed,
            "source": source,
            "has_full_text": full,
        }

    # -- 1–2. нормы и цитаты ---------------------------------------------- #
    def check_norms(self, rel: str, pages: list[tuple[int, str]]) -> None:
        rel_key = rel.rsplit(".", 1)[0]
        for page_no, text in pages:
            for cit in extract_citations(text):
                code = cit["code"]
                if SHORT_CODE_RE.match(code):
                    continue
                if code not in self.norms:
                    self.norms[code] = self._norm_passport(code)
                    self.scan.norms = [self.norms[c] for c in sorted(self.norms)]
                severity, message = classify(code, self.registry, self.replaced)
                if severity != "ok":
                    row = self.registry.get(code) or self.replaced.get(code)
                    hit = self.norm_hits.setdefault(code, {
                        "severity": severity, "message": message, "norm": code,
                        "replacement": replacement_hint(code, row),
                        "files": [], "count": 0,
                    })
                    hit["count"] += 1
                    if rel_key not in hit["files"]:
                        hit["files"].append(rel_key)
                    if not hit.get("quote_match"):
                        q_before, q_match, q_after = _code_excerpt(text, code)
                        if q_match:
                            hit["quote"] = f"{q_before}{q_match}{q_after}"
                            hit["quote_before"] = q_before
                            hit["quote_match"] = q_match
                            hit["quote_after"] = q_after
                            hit["quote_file"] = rel
                            hit["quote_page"] = page_no
                if self.db is None:
                    continue
                for code2, clause in pair_citations(cit["context"]):
                    if code2 != code:
                        continue
                    state = self.clause_state(code, clause)
                    if state != "no_clause":
                        # «нет текста нормы» — не ошибка проекта; индекса нет — молчим.
                        continue
                    q_before, q_match, q_after = _clause_excerpt(text, code, clause)
                    self.add(Finding(
                        "warn", "цитаты", rel, page_no,
                        f"ссылка «{clause}» не найдена в тексте {code} (фонд/индекс)",
                        f"{code}, {clause}",
                        "Проверить нумерацию пункта по действующей редакции",
                        quote=f"{q_before}{q_match}{q_after}" if q_match else "",
                        quote_before=q_before,
                        quote_match=q_match,
                        quote_after=q_after,
                        quote_file=rel,
                        quote_page=page_no,
                    ))

    # -- 3. комплектность -------------------------------------------------- #
    def check_completeness(self, names: list[str]) -> None:
        groups = {
            "Пояснительная записка (ПЗ/ОПЗ)": r"(^|[^А-Яа-я])(пз|опз)([^А-Яа-я]|$)",
            "Архитектурные решения (АР)": r"(^|[^А-Яа-я])ар(\d|$|[^А-Яа-я])",
            "Конструкции (КР/КЖ/КМ)": r"(кр|кж|км)\d*([^А-Яа-я]|$)",
            "Инженерные системы (ИОС/ОВ/ВК/ЭОМ)": r"(иос|ов\d|вк\d|эом|эс\d|сс\d)",
            "ПОС": r"пос(\d|$|[^А-Яа-я])",
            "ППР": r"ппр(\d|$|[^А-Яа-я])",
            "Сметы": r"(смет|gsfx|\.xml$)",
        }
        low = [n.lower() for n in names]
        missing = []
        for title, pattern in groups.items():
            rx = re.compile(pattern, re.IGNORECASE)
            if not any(rx.search(n) for n in low):
                missing.append(title)
        if missing:
            self.add(Finding(
                "warn", "комплект", "—", None,
                "в папке не найдены разделы: " + "; ".join(missing), "",
                "Проверить комплектность по СН 1.02.02-2023",
            ))

    # -- 4. состав ПОС/ППР ------------------------------------------------- #
    def check_composition(self, rel: str, pages: list[tuple[int, str]]) -> None:
        text = "\n".join(t for _, t in pages)
        low = text.lower()
        name = Path(rel).name.lower()
        if "сгп" in name or "схем" in name:
            return
        if "-км" in name or "монтаж" in name:
            self.add(Finding(
                "info", "ПОС/ППР", rel, None,
                "ППР на вид работ: состав проверяется по прил. В.2 (4 блока), не по В.1",
                "СН 1.03.04-2020, прил. В.2", "Проверить состав вручную по В.2",
            ))
            return
        if "ппр" in name:
            kind = "ppr"
        elif "пос" in name:
            kind = "pos"
        else:
            head_lines = [line.strip() for line in low.splitlines() if line.strip()][:12]

            def title_start(prefix: str) -> bool:
                return any(re.match(rf"^(?:#+\s*)?(?:\d+[.)]\s*)?{prefix}\b", line)
                           for line in head_lines)

            if title_start("проект организации строительства"):
                kind = "pos"
            elif title_start("проект производства работ"):
                kind = "ppr"
            else:
                return
        blocks = self.composition.get(kind, [])
        missing = missing_blocks(kind, low, blocks)
        if missing:
            self.add(Finding(
                "warn", "ПОС/ППР", rel, None,
                f"нет обязательных разделов приложения {'В' if kind == 'ppr' else 'Г'}: "
                + ", ".join(missing[:12]) + ("…" if len(missing) > 12 else ""),
                "СН 1.03.04-2020, прил. " + ("В" if kind == "ppr" else "Г"),
                "Дополнить документ отсутствующими разделами или назвать их как в приложении",
            ))
        if "не может служить основанием" not in re.sub(r"\s+", " ", low) and kind == "pos":
            self.add(Finding(
                "info", "ПОС/ППР", rel, None,
                "нет оговорки «не может служить основанием для производства работ»", "",
                "Добавить оговорку в общую часть ПОС",
            ))

    # -- 5–6. заглушки и подписи ------------------------------------------ #
    def check_placeholders(self, rel: str, pages: list[tuple[int, str]]) -> None:
        hard: dict[str, tuple[int, str, str, str]] = {}
        soft: dict[str, tuple[int, str, str, str]] = {}
        for page_no, text in pages:
            for m in PLACEHOLDER_RE.finditer(text):
                key = m.group(0).strip().lower()
                if key not in hard:
                    hard[key] = (page_no, *build_excerpt(text, m.start(), m.end()))
            for m in SOFT_PLACEHOLDER_RE.finditer(text):
                key = m.group(0).strip().lower()
                if key not in soft:
                    soft[key] = (page_no, *build_excerpt(text, m.start(), m.end()))
        for i, (frag, (page_no, q_before, q_match, q_after)) in enumerate(hard.items()):
            if i >= 8:
                self.add(Finding("warn", "заглушки", rel, None,
                                 f"ещё {len(hard) - 8} незаполненных фрагментов в файле", "",
                                 "Проверить документ на заглушки"))
                break
            self.add(Finding(
                "warn", "заглушки", rel, page_no,
                f"незаполненный фрагмент «{frag}»", "",
                "Заменить на конкретное значение или решение",
                quote=f"{q_before}{q_match}{q_after}" if q_match else "",
                quote_before=q_before,
                quote_match=q_match,
                quote_after=q_after,
                quote_file=rel,
                quote_page=page_no,
            ))
        for frag, (page_no, q_before, q_match, q_after) in list(soft.items())[:3]:
            self.add(Finding(
                "info", "заглушки", rel, page_no,
                f"формулировка без конкретики «{frag}»", "",
                "Проверить, не заменяет ли фраза конкретное решение",
                quote=f"{q_before}{q_match}{q_after}" if q_match else "",
                quote_before=q_before,
                quote_match=q_match,
                quote_after=q_after,
                quote_file=rel,
                quote_page=page_no,
            ))

    def check_signatures(self, rel: str, pages: list[tuple[int, str]]) -> None:
        """Пустые поля подписи у ролей листа согласования (детерминированная эвристика)."""
        stamp_words = ("изм", "лист", "подпис", "дата", "докум", "масштаб", "стади")
        for page_no, text in pages:
            lines = text.splitlines()
            for idx, line in enumerate(lines):
                m = SIGNATURE_RE.search(line)
                if not m:
                    continue
                tail = line[m.end():]
                if SIGNATURE_NAME_RE.search(tail) and not SIGNATURE_EMPTY_RE.search(tail):
                    continue          # рядом с ролью есть фамилия — подпись заполнена
                bare = not tail.strip(" \t:.-–—")
                is_stamp = bare and "___" not in tail and "заполнить" not in tail.lower()
                if is_stamp:
                    near = " ".join(lines[max(0, idx - 6):idx + 7]).lower()
                    if sum(1 for word in stamp_words if word in near) >= 2:
                        # Роль вырвана из таблицы штампа: фамилия может быть в графике.
                        self.add(Finding(
                            "info", "подписи", rel, page_no,
                            f"проверить подпись по оригиналу: {m.group(1).strip()} "
                            "(таблица штампа)", "",
                            "Сверить подпись с бумажным оригиналом или сканом",
                        ))
                        continue
                q_before, q_match, q_after = build_excerpt(line, m.start(), m.end())
                self.add(Finding(
                    "warn", "подписи", rel, page_no,
                    f"не заполнено поле подписи: {m.group(1).strip()}", "",
                    "Указать фамилию и инициалы или поставить подпись",
                    quote=f"{q_before}{q_match}{q_after}" if q_match else "",
                    quote_before=q_before,
                    quote_match=q_match,
                    quote_after=q_after,
                    quote_file=rel,
                    quote_page=page_no,
                ))

    # -- обход ------------------------------------------------------------- #
    def run(self) -> Scan:
        started = time.perf_counter()
        allowed = DOC_EXT | (TEXT_EXT if self.include_text else set())
        paths: list[Path] = []
        omitted = 0
        for p in sorted(self.root.rglob("*")):
            if not p.is_file():
                continue
            if any(part.startswith(".") or part == "__pycache__" for part in p.relative_to(self.root).parts):
                continue
            if p.suffix.lower() not in allowed:
                self.scan.skipped += 1
                self.scan.unsupported += 1
                continue
            if len(paths) >= MAX_FILES:
                omitted += 1
                continue
            paths.append(p)

        if omitted:
            self.scan.skipped += omitted
            self.scan.limit_omitted = omitted
            self.add(Finding(
                "warn", "комплект", "—", None,
                f"предел {MAX_FILES} файлов: не прочитано ещё {omitted}", "",
                "Разбить папку на части или поднять лимит",
            ))

        all_files = [p for p in self.root.rglob("*") if p.is_file()]
        self.scan.files_total = len(all_files)
        # Комплектность — по именам всех файлов: чертёж .dwg или смета .gsfx тоже закрывают раздел.
        names = [p.name for p in all_files]
        self.check_completeness(names)

        for p in paths:
            rel = p.relative_to(self.root).as_posix()
            try:
                self.scan.size_mb += p.stat().st_size / 1_048_576
                pages = file_text(p)
            except Exception as exc:  # noqa: BLE001
                self.scan.errors.append(f"{rel}: {type(exc).__name__}: {exc}")
                continue
            if p.suffix.lower() == ".pdf":
                try:
                    total_pages = pdf_pages_total(p)
                except Exception:  # noqa: BLE001
                    total_pages = 0
                if total_pages > MAX_PDF_PAGES:
                    self.scan.truncated += 1
                    self.add(Finding(
                        "warn", "комплект", rel, None,
                        f"PDF: прочитано {MAX_PDF_PAGES} из {total_pages} страниц — предел; "
                        "остальные не проверены", "",
                        "Проверить остальные страницы вручную",
                    ))
            if not pages:
                ext = p.suffix.lower()
                if ext in UNSUPPORTED_EXT:
                    self.add(Finding(
                        "info", "комплект", rel, None,
                        f"формат {ext} не проверяется (только DOCX/PDF); нужен ручной просмотр", "",
                        "Открыть файл вручную или выгрузить в DOCX/PDF",
                    ))
                else:
                    self.add(Finding("info", "комплект", rel, None,
                                     "текст не извлечён (скан без OCR или пустой файл)", "",
                                     "Прогнать OCR или исключить файл из аудита"))
                continue
            self.scan.files_scanned += 1
            self.scan.documents.append({"file": rel, "pages": len(pages),
                                        "chars": sum(len(t) for _, t in pages)})
            self.check_norms(rel, pages)
            self.check_composition(rel, pages)
            self.check_placeholders(rel, pages)
            self.check_signatures(rel, pages)

        if self.scan.files_scanned == 0:
            self.add(Finding(
                "warn", "комплект", "—", None,
                "текстовые документы не прочитаны: нет DOCX/PDF с текстовым слоем", "",
                "Добавить DOCX или PDF с текстом; сканы без OCR не проверяются",
            ))
        self._flush_norms()
        self.scan.norms = [self.norms[c] for c in sorted(self.norms)]

        if self.db is not None:
            self.db.close()
        self.scan.duration_s = round(time.perf_counter() - started, 2)
        self.scan.findings.sort(key=lambda f: ({"error": 0, "warn": 1, "info": 2}[f.severity],
                                              f.file, f.page or 0))
        return self.scan

    def _flush_norms(self) -> None:
        """Свёртка по шифрам: один шифр — одна строка со списком файлов."""
        for code, hit in self.norm_hits.items():
            files = hit["files"]
            shown = files[:3]
            where = ", ".join(shown) + (f" и ещё {len(files) - len(shown)}…"
                                        if len(files) > len(shown) else "")
            action = ("Заменить на действующий документ" if hit["severity"] == "error"
                      else "Подтвердить шифр и год по реестру ТНПА")
            self.add(Finding(
                hit["severity"], "нормы", where, None,
                f"{hit['message']} (встречается {hit['count']} раз)",
                code, action, list(files), hit.get("replacement", ""),
                quote=hit.get("quote", ""),
                quote_before=hit.get("quote_before", ""),
                quote_match=hit.get("quote_match", ""),
                quote_after=hit.get("quote_after", ""),
                quote_file=hit.get("quote_file", ""),
                quote_page=hit.get("quote_page"),
            ))


# --------------------------------------------------------------------------- #
def result_dict(scan: Scan) -> dict:
    counts = {"error": 0, "warn": 0, "info": 0}
    for f in scan.findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1
    penalty = min(6.0, 1.0 * counts["error"]) + min(3.0, 0.2 * counts["warn"]) \
        + min(1.0, 0.05 * counts["info"])
    score = max(0.0, round(10.0 - penalty, 1))
    if scan.files_scanned == 0:
        # Ни одного текстового документа: оценка не выставляется, а не «почти отлично».
        score = 0.0
    return {
        "meta": {
            "root": scan.root,
            "files_total": scan.files_total,
            "files_scanned": scan.files_scanned,
            "skipped": scan.skipped,
            "unsupported": scan.unsupported,
            "limit_omitted": scan.limit_omitted,
            "truncated": scan.truncated,
            "show_path": scan.show_path,
            "size_mb": round(scan.size_mb, 1),
            "duration_s": scan.duration_s,
            "corpus": scan.corpus or "дата не определена",
        },
        "summary": {**counts, "score": round(min(score, 10.0), 1)},
        "findings": [asdict(f) for f in scan.findings],
        "documents": scan.documents,
        "norms": scan.norms,
        "errors": scan.errors,
    }


def audit(path: Path, include_text: bool = False, show_path: bool = False) -> dict:
    return result_dict(Auditor(path, include_text=include_text, show_path=show_path).run())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--include-text", action="store_true",
                    help="включать .md/.txt/.csv (по умолчанию только docx/pdf)")
    ap.add_argument("--show-path", action="store_true",
                    help="печатать полный локальный путь в отчёте (по умолчанию только папка)")
    args = ap.parse_args()
    result = audit(Path(args.path), include_text=args.include_text, show_path=args.show_path)
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(payload, encoding="utf-8")
        s = result["summary"]
        print(f"files={result['meta']['files_scanned']} error={s['error']} warn={s['warn']} "
              f"info={s['info']} score={s['score']} -> {args.out}")
    else:
        print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


