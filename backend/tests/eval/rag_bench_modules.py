"""Load the ``scripts/bench/rag_bench`` package's modules for the benchmark-injection tests."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace


def benchmark_rag() -> SimpleNamespace:
    """Gather the ``scripts/bench/rag_bench`` package's modules under one name."""
    scripts_dir = Path(__file__).resolve().parents[3] / "scripts" / "bench"
    sys.path.insert(0, str(scripts_dir))
    try:
        from rag_bench import baselines
        from rag_bench import compare
        from rag_bench import corpus
        from rag_bench import fusion
        from rag_bench import parser
        from rag_bench import scoring
    finally:
        sys.path.remove(str(scripts_dir))
    return SimpleNamespace(
        baselines=baselines,
        compare=compare,
        corpus=corpus,
        fusion=fusion,
        parser=parser,
        scoring=scoring,
    )
