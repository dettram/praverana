"""Браузерные E2E-тесты интерфейса Праверана.by (Playwright, локальный uvicorn без внешней сети)."""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

import pytest
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
for folder in (ROOT / "app", ROOT / "scripts", ROOT / "samples"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import engine  # noqa: E402
import history  # noqa: E402
import make_demo  # noqa: E402
import server  # noqa: E402

pytestmark = pytest.mark.ui


def _find_chromium_executable() -> str | None:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None
    ms_pw = Path(local_app_data) / "ms-playwright"
    if not ms_pw.exists():
        return None
    candidates = sorted(
        list(ms_pw.glob("chromium_headless_shell-*/*/headless_shell.exe"))
        + list(ms_pw.glob("chromium-*/*/chrome.exe")),
        reverse=True,
    )
    return str(candidates[0]) if candidates else None


@pytest.fixture
def demo_project_dir(tmp_path: Path) -> Path:
    demo_dir = tmp_path / "samples" / "demo-project"
    make_demo.build(demo_dir)
    return demo_dir


@pytest.fixture(scope="module")
def _uvicorn_server():
    """Поднимает локальный FastAPI-сервер через uvicorn.Server на свободном сокете."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])

    config = uvicorn.Config(
        server.app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
    )
    uv_server = uvicorn.Server(config)
    thread = threading.Thread(target=uv_server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while not uv_server.started and time.monotonic() < deadline:
        time.sleep(0.02)

    ready = False
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{base_url}/", timeout=1.0) as resp:
                if resp.status == 200:
                    ready = True
                    break
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            time.sleep(0.05)

    if not ready:
        uv_server.should_exit = True
        thread.join(timeout=3.0)
        sock.close()
        pytest.fail(f"Локальный сервер uvicorn не поднялся на {base_url}")

    try:
        yield base_url
    finally:
        uv_server.should_exit = True
        thread.join(timeout=5.0)
        sock.close()
        server.JOBS.clear()


@pytest.fixture
def live_server(_uvicorn_server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """Изолирует рабочие папки сервера, истории и БД для каждого E2E-теста."""
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    history_dir = tmp_path / "history"
    history_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(server, "WORK", work_dir)
    monkeypatch.setattr(history, "HISTORY", history_dir)
    monkeypatch.setattr(engine, "DB", tmp_path / "missing.sqlite")
    monkeypatch.setattr(engine, "CORPUS_DEFAULT", tmp_path / "corpus")
    server.JOBS.clear()
    yield _uvicorn_server
    server.JOBS.clear()


@pytest.fixture(scope="module")
def browser():
    """Запускает Chromium через sync_playwright или скипает тест, если браузер недоступен."""
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.skip("Пакет playwright не установлен (запустите с uv run --with playwright)")

    pw = sync_playwright().start()
    launched = None
    try:
        try:
            launched = pw.chromium.launch(headless=True)
        except PlaywrightError:
            exe = _find_chromium_executable()
            if not exe:
                pw.stop()
                pytest.skip("Бинарник браузера Playwright не найден")
            try:
                launched = pw.chromium.launch(headless=True, executable_path=exe)
            except PlaywrightError as exc:
                pw.stop()
                pytest.skip(f"Не удалось запустить браузер Playwright: {exc}")
        yield launched
    finally:
        if launched is not None:
            launched.close()
        pw.stop()


def _open_isolated_page(browser, viewport: dict[str, int]):
    """Создаёт контекст и страницу с перехватом request, проверкой хостов и запретом внешней сети."""
    context = browser.new_context(viewport=viewport)
    page = context.new_page()
    external_requests: list[str] = []

    def _on_request(req):
        url = req.url
        parsed = urlparse(url)
        if parsed.scheme in ("http", "https") and parsed.hostname not in ("127.0.0.1", "localhost"):
            external_requests.append(url)

    def _handle_route(route):
        url = route.request.url
        parsed = urlparse(url)
        if parsed.scheme in ("http", "https") and parsed.hostname not in ("127.0.0.1", "localhost"):
            route.abort()
        else:
            route.continue_()

    page.on("request", _on_request)
    page.route("**/*", _handle_route)
    return context, page, external_requests


def test_landing_offline_and_cta_to_app(browser, live_server: str):
    context, page, external_requests = _open_isolated_page(browser, {"width": 1440, "height": 900})
    try:
        response = page.goto(f"{live_server}/", wait_until="domcontentloaded")
        assert response is not None and response.status == 200
        assert external_requests == [], f"Обнаружены внешние сетевые запросы: {external_requests}"

        cta = page.locator('main a[href="/app"]').first
        assert cta.is_visible()
        cta.click()
        page.wait_for_url(f"{live_server}/app")
        assert page.locator("#path").is_visible()
        assert external_requests == []
    finally:
        context.close()


@pytest.mark.parametrize(
    ("width", "height"),
    [
        (1440, 900),
        (390, 844),
    ],
)
def test_app_audit_flow_filters_and_search(
    browser,
    live_server: str,
    demo_project_dir: Path,
    width: int,
    height: int,
):
    context, page, external_requests = _open_isolated_page(browser, {"width": width, "height": height})
    try:
        response = page.goto(f"{live_server}/app", wait_until="domcontentloaded")
        assert response is not None and response.status == 200

        # До запуска проверки блок #intro виден, результаты скрыты
        assert page.locator("#intro").is_visible()
        assert not page.locator("#results").is_visible()

        # Ввод пути к демо-проекту и запуск кнопкой «Проверить»
        page.locator("#path").fill(str(demo_project_dir))
        page.locator("#run").click()

        page.locator("#tbody tr").first.wait_for(state="visible", timeout=15000)
        assert not page.locator("#intro").is_visible()
        assert page.locator("#results").is_visible()

        total_rows = page.locator("#tbody tr").count()
        assert total_rows > 0
        assert int(page.locator("#n-all").inner_text()) == total_rows

        # Переключение фильтров уровней
        for level in ("error", "warn", "info"):
            btn = page.locator(f'.filter[data-filter="{level}"]')
            btn.click()
            assert btn.get_attribute("aria-pressed") == "true"
            expected_count = int(page.locator(f"#n-{level}").inner_text())
            assert page.locator("#tbody tr").count() == expected_count
            if expected_count > 0:
                assert page.locator(f"#tbody tr .lvl.{level}").count() == expected_count

        all_btn = page.locator('.filter[data-filter="all"]')
        all_btn.click()
        assert all_btn.get_attribute("aria-pressed") == "true"
        assert page.locator("#tbody tr").count() == total_rows

        # Поиск по замечаниям (#q)
        search = page.locator("#q")
        search.fill("СНиП")
        filtered_rows = page.locator("#tbody tr").count()
        assert 0 < filtered_rows < total_rows
        assert "СНиП" in page.locator("#tbody").inner_text()

        search.fill("НЕИЗВЕСТНЫЙ_ШИФР_99999")
        assert page.locator("#tbody tr").count() == 0
        assert page.locator("#noresults").is_visible()

        search.fill("")
        assert page.locator("#tbody tr").count() == total_rows
        assert not page.locator("#noresults").is_visible()
        assert external_requests == []
    finally:
        context.close()


def test_app_missing_path_shows_role_alert(browser, live_server: str, tmp_path: Path):
    context, page, external_requests = _open_isolated_page(browser, {"width": 1440, "height": 900})
    try:
        page.goto(f"{live_server}/app", wait_until="domcontentloaded")
        missing = tmp_path / "nonexistent-project-dir"
        page.locator("#path").fill(str(missing))
        page.locator("#run").click()

        page.wait_for_function(
            "() => document.getElementById('alert') && document.getElementById('alert').textContent.trim().length > 0",
            timeout=5000,
        )
        alert = page.locator("#alert")
        assert alert.get_attribute("role") == "alert"
        assert alert.is_visible()
        assert "не найдена" in alert.inner_text().lower()
        assert external_requests == []
    finally:
        context.close()


def test_app_keyboard_tab_and_enter(browser, live_server: str, demo_project_dir: Path):
    context, page, external_requests = _open_isolated_page(browser, {"width": 1440, "height": 900})
    try:
        page.goto(f"{live_server}/app", wait_until="domcontentloaded")

        # Tab переводит фокус в поле пути (#path), следующий Tab — на кнопку «Проверить» (#run)
        page.keyboard.press("Tab")
        assert page.evaluate("() => document.activeElement && document.activeElement.id") == "path"

        page.keyboard.press("Tab")
        assert page.evaluate("() => document.activeElement && document.activeElement.id") == "run"

        page.keyboard.press("Shift+Tab")
        assert page.evaluate("() => document.activeElement && document.activeElement.id") == "path"

        # Запуск проверки клавишей Enter из поля ввода пути
        page.locator("#path").fill(str(demo_project_dir))
        page.keyboard.press("Enter")

        page.locator("#tbody tr").first.wait_for(state="visible", timeout=15000)
        assert page.locator("#tbody tr").count() > 0
        assert external_requests == []
    finally:
        context.close()


def _find_local_axe_script() -> Path | None:
    env_path = os.environ.get("AXE_SCRIPT_PATH")
    candidates = [
        Path(env_path) if env_path else None,
        ROOT / "tests" / "vendor" / "axe.min.js",
        ROOT / "node_modules" / "axe-core" / "axe.min.js",
    ]
    for candidate in candidates:
        if candidate and candidate.is_file():
            return candidate
    return None


def _soft_a11y_audit(page) -> list[str]:
    """Базовая офлайн-проверка доступности DOM, когда бандл axe.min.js отсутствует."""
    return page.evaluate(
        """() => {
        const issues = [];
        if (!document.documentElement.lang) issues.push('missing html[lang]');
        if (!document.querySelector('main')) issues.push('missing <main> landmark');
        if (!document.querySelector('h1')) issues.push('missing <h1>');
        for (const img of document.querySelectorAll('img')) {
            if (!img.hasAttribute('alt')) issues.push('img without alt: ' + (img.src || ''));
        }
        for (const ctrl of document.querySelectorAll('input:not([type="hidden"]):not(.hide), button:not(.hide)')) {
            const label = ctrl.getAttribute('aria-label')
                || ctrl.getAttribute('aria-labelledby')
                || (ctrl.id && document.querySelector(`label[for="${ctrl.id}"]`)?.textContent)
                || ctrl.closest('label')?.textContent
                || ctrl.textContent;
            if (!label || !label.trim()) {
                issues.push('unlabeled control: ' + (ctrl.id || ctrl.tagName));
            }
        }
        return issues;
    }"""
    )


def test_app_axe_core_zero_critical(browser, live_server: str):
    context, page, _ = _open_isolated_page(browser, {"width": 1440, "height": 900})
    try:
        page.goto(f"{live_server}/app", wait_until="domcontentloaded")
        soft_issues = _soft_a11y_audit(page)
        assert soft_issues == [], f"Ошибки базовой DOM-доступности: {soft_issues}"
        assert page.locator("#alert").get_attribute("role") == "alert"
        assert page.locator("#status").get_attribute("aria-live") == "polite"

        axe_script = _find_local_axe_script()
        if axe_script is None:
            pytest.skip("axe.min.js недоступен офлайн (внешняя сеть запрещена); мягкая DOM-проверка пройдена")

        page.add_script_tag(path=str(axe_script))
        violations = page.evaluate(
            """async () => {
            const res = await window.axe.run();
            return res.violations.filter(v => v.impact === 'critical');
        }"""
        )
        assert violations == [], f"Найдены critical-нарушения axe-core: {violations}"
    finally:
        context.close()
