"""Шапка /app: дата реестра берётся из result.meta.corpus, а не зашита строкой."""
import re
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "app" / "ui" / "index.html"


def page_text() -> str:
    return PAGE.read_text(encoding="utf-8")


def header_block(text: str) -> str:
    match = re.search(r"<header\b.*?</header>", text, re.S)
    assert match, "в index.html нет <header>"
    return match.group(0)


def test_header_has_registry_date_slot():
    header = header_block(page_text())
    assert 'id="registry-date"' in header
    # До прогона даты нет: нейтральная подпись, без выдуманной даты.
    assert "реестр ТНПА" in header


def test_header_has_no_hardcoded_registry_date():
    header = header_block(page_text())
    assert "18.11.2026" not in header
    assert not re.search(r"реестр на \d{2}\.\d{2}\.\d{4}", header)


def test_registry_date_is_filled_from_meta_corpus():
    text = page_text()
    script = "\n".join(re.findall(r"<script\b.*?</script>", text, re.S))
    assert "meta.corpus" in script or "meta && result.meta.corpus" in script
    assert "registry-date" in script
    # Обновление вызывается из render(), то есть после каждого прогона.
    render_body = script.split("function render()", 1)[1].split("function ", 1)[0]
    assert "renderRegistryDate()" in render_body


def test_undefined_corpus_is_shown_honestly():
    script = "\n".join(re.findall(r"<script\b.*?</script>", page_text(), re.S))
    assert "дата не определена" in script
