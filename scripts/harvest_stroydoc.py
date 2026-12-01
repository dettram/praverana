"""Сбор корпуса ТНПА из фонда РУП «Стройтехнорм» (normy.by / СтройДок).

Только для локального индекса: PDF и корпус в репозиторий не коммитятся.
    python scripts/harvest_stroydoc.py --mandatory
    python scripts/harvest_stroydoc.py --codes-file data/registry-extra.csv --report
"""
from __future__ import annotations
import argparse, csv, datetime, hashlib, json, os, re, ssl, time, urllib.parse, urllib.request

BASE = "https://normy.by"
TYPES = (13, 14, 23, 5, 6, 2, 4)
STATUS = {"0": "действует", "1": "не действует", "2": "проект"}
HEADER = ["№", "Шифр", "Наименование", "Вид", "Введён (утверждён)", "Последнее изменение",
          "Статус", "Заменяет / чем заменён", "Источник"]
UA = {"User-Agent": "Mozilla/5.0",
      "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
      "X-Requested-With": "XMLHttpRequest", "Referer": BASE + "/fond.php"}
_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE


def post(path, data="", timeout=60, tries=3):
    for k in range(tries):
        try:
            rq = urllib.request.Request(BASE + path, data=data.encode(), headers=UA)
            return urllib.request.urlopen(rq, timeout=timeout, context=_CTX).read().decode("utf-8", "ignore")
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(2 * (k + 1))
    return ""


def clean(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).replace("&nbsp;", " ").strip()


def rows(payload):
    body = payload[1] if isinstance(payload, list) else payload
    return list(body.values()) if isinstance(body, dict) else (body or [])


def split_name(html):
    html = html or ""
    m = re.search(r"<b>(.*?)</b>", html, re.S)
    if m:
        return clean(m.group(1)), clean(re.sub(r"<b>.*?</b>", "", html, flags=re.S))
    parts = re.split(r"<br\s*/?>", html, maxsplit=1)
    return clean(parts[0]), clean(parts[1]) if len(parts) > 1 else ""


def kind(code):
    for k in ("Изменение", "СНБ", "СН", "СП", "ТКП", "ГОСТ", "СТБ", "СанПиН"):
        if code.startswith(k):
            return k
    return "иное"


def safe_name(code):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", code).strip(" .")[:120]


def norm_code(code):
    return re.sub(r"\s+", " ", (code or "").replace("\xa0", " ")).strip()


def match_key(code):
    return re.sub(r"[\s\xa0]", "", code or "").upper()


def file_stem(code, docid):
    return safe_name(code) or ("doc-%s" % docid)


def iso_to_ru(value):
    v = (value or "").strip()
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", v)
    return "%s.%s.%s" % (m.group(3), m.group(2), m.group(1)) if m else v


def is_inside_repo(path):
    p = os.path.abspath(path)
    while True:
        if os.path.isdir(os.path.join(p, ".git")):
            return True
        parent = os.path.dirname(p)
        if parent == p:
            return False
        p = parent


def fond_page(page, code=""):
    q = {"codename": "", "code": code, "name": "", "datefrom": "", "dateto": "",
         "kgs": "", "mks": "", "block": "0", "page": page}
    for t in TYPES:
        q["doctype[%d]" % t] = "on"
    return rows(json.loads(post("/fond_list.php", urllib.parse.urlencode(q))))


def catalog(sleep=0.4, max_pages=200):
    out = []
    for p in range(max_pages):
        chunk = fond_page(p)
        if not chunk:
            break
        out += chunk
        time.sleep(sleep)
    return out


def mandatory():
    return rows(json.loads(post("/mand_list.php")))


def card(docid):
    html = post("/fond_card.php", "id=%s" % docid)
    meta = {clean(k): clean(v) for k, v in
            re.findall(r'<td class="doc-card-header">(.*?)</td><td>(.*?)</td>', html, re.S)}
    meta["linked_ids"] = re.findall(r'data-id="(\d+)"', html)
    return meta


def text_path(docid):
    s = post("/mand_text.php", "id=%s" % docid).strip()
    return s if s.endswith(".pdf") else None


def download(rel, dest):
    rq = urllib.request.Request(BASE + "/" + rel.lstrip("/"),
                                headers={"User-Agent": "Mozilla/5.0", "Referer": BASE + "/mand.php"})
    blob = urllib.request.urlopen(rq, timeout=180, context=_CTX).read()
    if not blob.startswith(b"%PDF"):
        raise ValueError("ответ не PDF")
    with open(dest, "wb") as fh:
        fh.write(blob)
    return len(blob), hashlib.sha256(blob).hexdigest()


def pdf_stats(path):
    try:
        import pypdf
        r = pypdf.PdfReader(path)
        text = "".join((p.extract_text() or "") for p in r.pages[:5])
        return {"pages": len(r.pages), "text_sample": len(text), "scan": len(text) < 200}
    except Exception as exc:
        return {"pages": 0, "text_sample": 0, "scan": None, "pdf_error": type(exc).__name__}


def load_codes(path):
    out = set()
    with open(path, encoding="utf-8-sig") as fh:
        for row in csv.reader(fh, delimiter=";"):
            if len(row) > 1 and row[1] and row[1] != "Шифр":
                out.add(match_key(row[1]))
    return out


def registry_row(i, code, name, date, status, docid, today):
    return [i, code, name, kind(code), iso_to_ru(date), "", "Статус на " + today,
            STATUS.get(str(status), "уточнить"), "%s (docid %s)" % (BASE, docid)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.expanduser("~/.stroy-audit/corpus"))
    ap.add_argument("--mandatory", action="store_true")
    ap.add_argument("--codes-file", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sleep", type=float, default=1.0)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-card", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--allow-in-repo", action="store_true")
    a = ap.parse_args()

    if is_inside_repo(a.out) and not a.allow_in_repo:
        raise SystemExit("ОТКАЗ: --out внутри git-репозитория. Корпус держи вне репозитория "
                         "(по умолчанию ~/.stroy-audit/corpus).")

    os.makedirs(a.out, exist_ok=True)
    pdfdir = os.path.join(a.out, "pdf")
    os.makedirs(pdfdir, exist_ok=True)
    mpath = os.path.join(a.out, "manifest.json")
    done = {}
    if os.path.exists(mpath):
        for r in json.load(open(mpath, encoding="utf-8")):
            if r.get("file") and os.path.exists(r["file"]):
                done[str(r["docid"])] = r

    items = mandatory() if a.mandatory else catalog()
    wanted = load_codes(a.codes_file) if a.codes_file else None
    today = datetime.date.today().strftime("%d.%m.%Y")
    man, reg, ok = [], [], 0

    for r in items:
        docid = str(r["docid"])
        if r.get("code"):
            code, name = norm_code(r["code"]), clean(r.get("name", ""))
        else:
            code, name = split_name(r.get("name", ""))
            code = norm_code(code)
        if wanted and match_key(code) not in wanted:
            continue
        if a.limit and len(man) >= a.limit:
            break
        dest = os.path.join(pdfdir, file_stem(code, docid) + ".pdf")
        rec = {"docid": docid, "code": code, "name": name,
               "date": iso_to_ru(r.get("activitydate", "")), "status": r.get("status", "0"), "file": None}
        if docid in done:
            rec = done[docid]
            ok += 1
        else:
            try:
                if not a.no_card:
                    c = card(docid)
                    rec["meta"] = c
                    rec["order"] = c.get("Документ о введении", "")
                if not a.dry_run:
                    rel = text_path(docid)
                    if rel:
                        size, sha = download(rel, dest)
                        rec.update(file=dest, bytes=size, sha256=sha)
                        rec.update(pdf_stats(dest))
                        ok += 1
                    else:
                        rec["no_text"] = True
            except Exception as exc:
                rec["error"] = "%s: %s" % (type(exc).__name__, exc)
        man.append(rec)
        reg.append(registry_row(len(man), code, name, rec.get("date", ""),
                                rec.get("status", "0"), docid, today))
        print("[%d] %s -> %s" % (len(man), code, "PDF" if rec.get("file") else "нет текста"))
        time.sleep(a.sleep)

    json.dump(man, open(mpath, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    with open(os.path.join(a.out, "02-Реестр.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(HEADER)
        w.writerows(reg)
    if a.report:
        lines = ["# Покрытие корпуса на %s" % today, "",
                 "- всего записей: %d" % len(man),
                 "- с полным текстом: %d" % ok,
                 "- без текста: %d" % sum(1 for r in man if r.get("no_text")),
                 "- ошибок: %d" % sum(1 for r in man if r.get("error")), "", "## Дыры", ""]
        lines += ["- %s (docid %s)" % (r["code"], r["docid"]) for r in man if not r.get("file")]
        open(os.path.join(a.out, "coverage.md"), "w", encoding="utf-8").write("\n".join(lines))
    print("ГОТОВО: %d/%d с полным текстом -> %s" % (ok, len(man), a.out))


if __name__ == "__main__":
    main()
