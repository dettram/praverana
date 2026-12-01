"""Локальный сервер аудита проекта: папка → замечания → DOCX/PDF.

  uv run --with fastapi --with uvicorn --with python-docx --with pypdf --with python-multipart \
      python app/server.py

  Открыть http://127.0.0.1:8765
Всё считается на этой машине, файлы никуда не выгружаются.
"""
from __future__ import annotations

import errno
import logging
import shutil
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from engine import audit  # noqa: E402
from history import compare, fingerprint, list_runs, previous, save  # noqa: E402
from markdoc import mark_all  # noqa: E402
from report import build_docx, to_pdf  # noqa: E402

app = FastAPI(title="Праверана.by", docs_url=None, redoc_url=None)
app.mount("/assets", StaticFiles(directory=str(HERE / "ui" / "assets")), name="assets")

log = logging.getLogger("praverana")


def friendly_error(exc: BaseException) -> str:
    """Человеческая причина и шаг; технический текст остаётся в логе сервера."""
    if isinstance(exc, PermissionError):
        return "Нет доступа к папке. Проверьте права или выберите другую."
    if isinstance(exc, FileNotFoundError):
        return "Папка не найдена. Проверьте путь."
    if isinstance(exc, OSError) and exc.errno == errno.EBUSY:
        return "Папка занята другой программой. Закройте её и повторите."
    if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EPERM):
        return "Нет доступа к папке. Проверьте права или выберите другую."
    return "Не удалось выполнить проверку. Подробности — в логе сервера."
JOBS: dict[str, dict] = {}
WORK = Path(tempfile.gettempdir()) / "stroy-audit-ui"
WORK.mkdir(parents=True, exist_ok=True)
WORK_MAX_AGE_H = 24
JOBS_LIMIT = 50


def clean_work(root: Path = WORK, max_age_h: float = WORK_MAX_AGE_H,
               now: datetime | None = None) -> list[str]:
    """Удаляет временные папки загрузок старше max_age_h часов."""
    now_ts = (now or datetime.now()).timestamp()
    removed = []
    if not root.exists():
        return removed
    for child in root.iterdir():
        try:
            if child.is_dir() and now_ts - child.stat().st_mtime > max_age_h * 3600:
                shutil.rmtree(child, ignore_errors=True)
                removed.append(child.name)
        except OSError:
            continue
    return removed


def drop_job(job_id: str) -> None:
    """Убирает задачу из памяти и её временные папки."""
    JOBS.pop(job_id, None)
    shutil.rmtree(WORK / job_id, ignore_errors=True)
    shutil.rmtree(WORK / f"report-{job_id}", ignore_errors=True)


def remember_job(job_id: str, **fields) -> None:
    JOBS[job_id] = {"state": "queued", "result": None, "error": None, **fields}
    while len(JOBS) > JOBS_LIMIT:
        old = next((key for key, value in JOBS.items()
                    if key != job_id and value.get("state") in ("done", "error")), None)
        if old is None:
            break
        drop_job(old)


def run_job(job_id: str, path: Path, include_text: bool, history_key: str | None = None,
            source: str = "path", label: str | None = None) -> None:
    job = JOBS[job_id]
    job["state"] = "running"
    try:
        prev = previous(str(path), exclude_last=False, key=history_key)
        result = audit(path, include_text=include_text)
        result["meta"]["date"] = datetime.now().strftime("%d.%m.%Y %H:%M")
        result["meta"]["source"] = source
        if label:
            result["meta"]["display_name"] = label
        if history_key:
            result["meta"]["history_key"] = history_key
        result["history"] = {
            "runs": list_runs(str(path), key=history_key),
            "previous": compare(prev, result) if prev else None,
        }
        save(result, key=history_key)
        job["result"] = result
        job["state"] = "done"
    except Exception as exc:  # noqa: BLE001
        job["state"] = "error"
        log.exception("audit failed for %s", path)
        job["error"] = friendly_error(exc)


def ensure_marked(job_id: str) -> tuple[Path, list[dict]]:
    """Размечает DOCX один раз на задачу; возвращает папку и статистику."""
    job = JOBS[job_id]
    out_dir = WORK / f"report-{job_id}" / "marked"
    if job.get("marked_reports") is not None:
        return out_dir, job["marked_reports"]
    reports = mark_all(job["result"], Path(job["path"]), out_dir)
    job["marked_reports"] = reports
    return out_dir, reports


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse((HERE / "ui" / "landing.html").read_text(encoding="utf-8"))


@app.get("/app", response_class=HTMLResponse)
def app_page() -> HTMLResponse:
    return HTMLResponse((HERE / "ui" / "index.html").read_text(encoding="utf-8"))


@app.get("/brand", response_class=HTMLResponse)
def brand_page() -> HTMLResponse:
    return HTMLResponse((HERE / "ui" / "brand" / "index.html").read_text(encoding="utf-8"))


@app.get("/review", response_class=HTMLResponse)
def review_page() -> HTMLResponse:
    return HTMLResponse((HERE / "ui" / "review.html").read_text(encoding="utf-8"))


@app.get("/manifest.webmanifest")
def manifest() -> FileResponse:
    return FileResponse(str(HERE / "ui" / "assets" / "manifest.webmanifest"),
                        media_type="application/manifest+json")


@app.post("/api/audit")
def start(payload: dict) -> JSONResponse:
    raw = (payload.get("path") or "").strip().strip('"')
    if not raw:
        raise HTTPException(400, "Укажите путь к папке проекта")
    path = Path(raw)
    if not path.exists() or not path.is_dir():
        raise HTTPException(400, "Папка не найдена")
    job_id = uuid.uuid4().hex[:12]
    remember_job(job_id, path=str(path))
    history_key = fingerprint(path)
    threading.Thread(target=run_job, args=(job_id, path, bool(payload.get("include_text")),
                                          history_key, "path", path.name),
                     daemon=True).start()
    return JSONResponse({"job": job_id})


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...), include_text: bool = Form(True)) -> JSONResponse:
    if not files:
        raise HTTPException(400, "Файлы не получены")
    root = WORK / uuid.uuid4().hex[:12]
    root.mkdir(parents=True, exist_ok=True)
    tops = []
    for f in files:
        rel = (f.filename or "file").replace("\\", "/").lstrip("/")
        rel = "/".join(part for part in rel.split("/") if part not in ("..", "."))
        tops.append(rel.split("/")[0] if "/" in rel else "")
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("wb") as fh:
            shutil.copyfileobj(f.file, fh)
    label = tops[0] if tops and tops[0] and all(t == tops[0] for t in tops) \
        else "Загруженные документы"
    job_id = uuid.uuid4().hex[:12]
    remember_job(job_id, path=str(root))
    history_key = fingerprint(root)
    threading.Thread(target=run_job, args=(job_id, root, include_text, history_key, "upload", label),
                     daemon=True).start()
    return JSONResponse({"job": job_id, "label": label})


@app.get("/api/audit/{job_id}")
def status(job_id: str) -> JSONResponse:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Задача не найдена")
    return JSONResponse({"state": job["state"], "error": job.get("error"),
                         "result": job.get("result")})


@app.get("/api/report/{job_id}.{fmt}")
def report(job_id: str, fmt: str) -> FileResponse:
    job = JOBS.get(job_id)
    if not job or job["state"] != "done":
        raise HTTPException(404, "Отчёт ещё не готов")
    if fmt not in ("docx", "pdf"):
        raise HTTPException(400, "Формат: docx или pdf")
    out_dir = WORK / f"report-{job_id}"
    out_dir.mkdir(parents=True, exist_ok=True)
    docx_path = out_dir / "audit-report.docx"
    pdf_path = out_dir / "audit-report.pdf"
    _, marked = ensure_marked(job_id)
    if not docx_path.exists():
        build_docx(job["result"], docx_path, marked=marked)
    if fmt == "docx":
        return FileResponse(str(docx_path), filename="praverana-report.docx",
                            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    if not pdf_path.exists():
        try:
            to_pdf(docx_path, pdf_path)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(500, f"Не удалось собрать PDF: {exc}. DOCX доступен.") from exc
    return FileResponse(str(pdf_path), filename="praverana-report.pdf", media_type="application/pdf")


@app.get("/api/marked/{job_id}.zip")
def marked_zip(job_id: str) -> FileResponse:
    job = JOBS.get(job_id)
    if not job or job["state"] != "done":
        raise HTTPException(404, "Разметка ещё не готова")
    out_dir, reports = ensure_marked(job_id)
    placed = [r for r in reports if r.get("comments")]
    if not placed:
        raise HTTPException(404, "В этом проекте нечего размечать (нет DOCX с замечаниями)")
    zip_path = WORK / f"report-{job_id}" / "marked.zip"
    if not zip_path.exists():
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in out_dir.rglob("*.docx"):
                zf.write(f, f.relative_to(out_dir).as_posix())
    return FileResponse(str(zip_path), filename="praverana-marked.zip",
                        media_type="application/zip")


clean_work()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")
