"""s04a — clean/raw predictions of every model vs gold_standard.json → benchmark_report.md + .csv. §3 s04_benchmark.

Per model: deletion recall / precision, CER of handwritten text, % valid JSON, % anchored ops, seconds per slice.
"""
from __future__ import annotations

from pathlib import Path


def cer(ref: str, hyp: str) -> float:
    """Character error rate: Levenshtein distance / len(ref) (1.0 if ref is empty and hyp is not)."""
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, a in enumerate(ref, 1):
        cur = [i]
        for j, b in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a != b)))
        prev = cur
    return prev[-1] / len(ref)


def benchmark(run_dir: Path, gold_path: Path) -> Path:
    raise NotImplementedError("V4")
