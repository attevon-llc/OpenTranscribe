"""Write RTTM ``SPEAKER`` lines from speaker-labelled words."""

from __future__ import annotations

from typing import Any


def words_to_rttm(words: list[dict[str, Any]], uri: str = "file") -> str:
    """Collapse consecutive same-speaker words into RTTM ``SPEAKER`` lines."""
    lines: list[str] = []
    run_start: float | None = None
    run_end: float | None = None
    run_spk: Any = None
    for w in words:
        spk = w.get("speaker")
        raw_start = w.get("start")
        if spk is None or raw_start is None:
            continue
        start = float(raw_start)
        raw_end = w.get("end")
        end = float(raw_end) if raw_end is not None else start
        if spk == run_spk and run_end is not None and start - run_end <= 0.5:
            run_end = max(run_end, end)
        else:
            if run_spk is not None and run_start is not None and run_end is not None:
                lines.append(_rttm_line(uri, run_start, run_end, run_spk))
            run_spk, run_start, run_end = spk, start, end
    if run_spk is not None and run_start is not None and run_end is not None:
        lines.append(_rttm_line(uri, run_start, run_end, run_spk))
    return "\n".join(lines) + ("\n" if lines else "")


def _rttm_line(uri: str, start: float, end: float, speaker: Any) -> str:
    dur = max(0.0, end - start)
    return f"SPEAKER {uri} 1 {start:.3f} {dur:.3f} <NA> <NA> {speaker} <NA> <NA>"
