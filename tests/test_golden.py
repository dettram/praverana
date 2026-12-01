from pathlib import Path

import benchmark

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "tests" / "golden"


def test_golden_precision_and_recall_gate():
    report = benchmark.run_benchmark(GOLDEN)
    overall = report["overall"]
    assert overall["precision"] >= 0.95, overall
    assert overall["recall"] >= 0.85, overall


def test_golden_has_clean_and_seeded_cases():
    dirs = [p for p in GOLDEN.iterdir() if p.is_dir() and (p / "expected.json").exists()]
    assert 5 <= len(dirs) <= 10
    clean = [p for p in dirs
             if not __import__("json").loads((p / "expected.json").read_text(encoding="utf-8"))["expected"]]
    seeded = [p for p in dirs if p not in clean]
    assert len(clean) >= 5
    assert len(seeded) >= 5
