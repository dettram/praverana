"""Проверка demo.json: CI ловит регрессии демо-находок.

  python app/engine.py --path samples/demo-project --out demo.json
  python tools/check-demo.py demo.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> int:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "demo.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    findings = data.get("findings", [])
    messages = "\n".join(f.get("message", "") for f in findings).lower()
    codes = {f.get("norm", "") for f in findings}

    assert data["meta"]["files_scanned"] == 6, data["meta"]
    # В CI нет фонда и индекса: часть шифров законно уходит в «нет в реестре»,
    # поэтому проверяем не точное число, а обязательные находки демо-контракта.
    assert len(findings) >= 8, [f.get("message", "")[:80] for f in findings]
    assert data["summary"]["error"] >= 1, data["summary"]
    assert data["summary"]["warn"] >= 1, data["summary"]
    assert any(c in codes for c in ("СНБ 2.04.02-2000", "СНиП 2.01.07-85")), codes
    assert "99.99.99" in messages
    assert "ххх" in messages or "___" in messages
    assert "формат .xlsx не проверяется" in messages
    assert "нет обязательных разделов" not in messages
    print(f"demo ok: {len(findings)} findings, score {data['summary']['score']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
