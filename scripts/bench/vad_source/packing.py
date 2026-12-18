"""Windows of speech chunks: the packer faster-whisper's batched pipeline uses, via wn_windows.

``scripts/bench/wn_oracle`` is a flat directory of scripts, not a package, so it joins ``sys.path`` on
first use. ``wn_windows.window_ranges`` applies faster-whisper's ``collect_chunks`` to the sample
indices, so the windows are exactly what the pipeline would decode for these chunks.
"""

from __future__ import annotations

import functools
import importlib
import sys
from pathlib import Path
from types import ModuleType

SR = 16000
_WN_ORACLE = str(Path(__file__).resolve().parents[1] / 'wn_oracle')


@functools.cache
def wn_module(name: str) -> ModuleType:
    """A module of ``scripts/bench/wn_oracle`` (``wn_windows``, ``wn_hyp_files``)."""
    if _WN_ORACLE not in sys.path:
        sys.path.insert(0, _WN_ORACLE)
    return importlib.import_module(name)


def windows_of(
    n_samples: int, chunks: list[dict[str, int]]
) -> tuple[list[list[list[int]]], list[dict[str, float]]]:
    """``(ranges, meta)`` of each window: source sample ranges, and ``offset`` / ``duration``."""
    ranges, meta = wn_module('wn_windows').window_ranges(n_samples, chunks)
    return ranges, meta


def ranges_seconds(ranges: list[list[list[int]]]) -> list[tuple[float, float]]:
    """Every window's source ranges as ``(start_s, end_s)``, in file order."""
    return [(a / SR, b / SR) for window in ranges for a, b in window]
