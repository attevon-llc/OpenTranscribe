"""The ladder's rows from the files the legs wrote: score files and ``ot-paper-run/v1`` run files.

A leg's model, precision and diarization mode are read from its own run file (``system.models`` and
``system.precision``), so a report needs neither the manifest nor the code that generated the leg.
Errors are pooled as sums over reference words (never a mean of per-recording rates), like the
paper's accuracy rows.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from paper_bench import collect, schema, stats
from paper_bench.ladder_analysis import Row
from paper_bench.schema import RunDoc

WER_KEY = ('asr', 'wer')
DER_KEY = ('diar_words', 'der_collar_0.25')
JER_KEY = ('diar_words', 'jer')


class _LadderLegs:
    """``in`` is true for the id of a ladder leg (a directory name under the results root)."""

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and schema.LADDER_ID.match(name) is not None


def _pooled(
    scores: Mapping[tuple[str, str, str], Mapping[str, tuple[float, float]]],
    system: str,
    key: tuple[str, str],
) -> tuple[float | None, int]:
    """Pooled value of one metric over every dataset of one system, and its recordings."""
    kind, metric = key
    num: list[float] = []
    den: list[float] = []
    for (score_kind, score_system, _), cells in scores.items():
        if (score_kind, score_system) != (kind, system):
            continue
        for name, (errors, n) in cells.items():
            if name.partition('|')[2] == metric:
                num.append(errors)
                den.append(n)
    return stats.pooled_ratio(num, den), len(num)


def _latest_runs(docs_root: Path) -> dict[str, RunDoc]:
    """The newest run file of every ladder leg (windows sort as UTC timestamps)."""
    latest: dict[str, RunDoc] = {}
    for run in collect.load_runs(docs_root, _LadderLegs()):
        old = latest.get(run.system.id)
        if old is None or run.window_id >= old.window_id:
            latest[run.system.id] = run
    return latest


def _row(
    run: RunDoc, scores: Mapping[tuple[str, str, str], Mapping[str, tuple[float, float]]]
) -> Row:
    done = [f for f in run.files if f.status == 'completed' and f.wall_s]
    audio_s = sum(f.duration_s for f in done)
    wall_s = sum(f.wall_s or 0.0 for f in done)
    peaks = [f.peak_vram_process_mib for f in done if f.peak_vram_process_mib is not None]
    wer, n_recordings = _pooled(scores, run.system.id, WER_KEY)
    model = run.system.models[0] if run.system.models else {}
    return Row(
        leg=run.system.id,
        model=model.get('catalog_id', run.system.id),
        family=model.get('family', ''),
        precision=run.system.precision.get('asr', ''),
        diar_mode=run.system.precision.get('diar_mode', ''),
        wer=wer,
        der=_pooled(scores, run.system.id, DER_KEY)[0],
        jer=_pooled(scores, run.system.id, JER_KEY)[0],
        rtfx=audio_s / wall_s if wall_s else None,
        peak_vram_mib=max(peaks) if peaks else None,
        n_recordings=n_recordings,
        audio_h=audio_s / 3600,
    )


def collect_rows(docs_root: Path) -> list[Row]:
    """One row per ladder leg that has a run file, in leg-id order."""
    scores = collect.load_scores(docs_root, _LadderLegs())
    return [_row(run, scores) for _, run in sorted(_latest_runs(docs_root).items())]


def recorded_rtfx(docs_root: Path) -> dict[str, float]:
    """Speed of every finished leg, by leg id (the time estimate prefers these)."""
    return {r.leg: r.rtfx for r in collect_rows(docs_root) if r.rtfx is not None}


def hardware(docs_root: Path) -> str:
    """The card the newest leg ran on, as its run file's identity names it (``n/m`` if none)."""
    for _, run in sorted(_latest_runs(docs_root).items(), reverse=True):
        name = (run.identity.get('gpu') or {}).get('name')
        if name:
            return str(name)
    return 'n/m'
