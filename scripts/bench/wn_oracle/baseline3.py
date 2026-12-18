#!/usr/bin/env python3
"""The baseline-3 dev loop's plan and side-by-side table (``run-baseline3.sh`` calls both).

    python3 scripts/bench/wn_oracle/baseline3.py plan --manifest docs/results/benchmark-corpus/parity_baseline3.json
    python3 scripts/bench/wn_oracle/baseline3.py table --manifest M --out RUN_DIR

``plan`` prints one line per corpus manifest and audio root, tab separated:
``<corpus manifest> <audio root name> <recording ids, comma separated>``, so each
faster-whisper call reads one audio root. It also prints ``refs <id> <reference subdirectory>``
lines for the reference links.

``table`` reads a run directory laid out by ``run-baseline3.sh``::

    RUN_DIR/{fw,native}/...            hypothesis runs (scripts/bench/wn_oracle/wn_hyp_files.py)
    RUN_DIR/scores.{fw,native}.json    score_asr_parity.py output over the three recordings

and prints one row per recording and a total, each metric as ``faster-whisper | ot-whisper``:
WER, words starting within 100 ms of the reference, word match rate, real-time factor
(wall / audio, lower is faster), windows whose tokens differ, and word differences between the
two hypotheses. Then the head-to-head word timing (WN plan section 5.9's acceptance row): on
windows both engines decoded to the same tokens, the share of ot-whisper's words starting within
one 20 ms frame, and within 100 ms, of faster-whisper's same word, and how many words that
compared. A word belongs to the window (``RUN_DIR/fw/windows/<id>/windows.json``) whose span is
nearest its start; a window whose word lists differ is skipped. It writes the same numbers to
``RUN_DIR/summary.json``. A side that has not run (``--native-device host`` stopped early, or a
run directory filled by hand) shows ``-``. Standard library only.
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Any, cast

SIDES = ('fw', 'native')
SAMPLE_RATE = 16_000
# Head-to-head start limits: one encoder frame, and the reference column's 100 ms. Times are
# rounded to 10 ms on both sides, so the float slack only absorbs representation error.
FRAME_S, NEAR_S, SLACK_S = 0.02, 0.1, 1e-6
METRICS = (
    ('wer', 'WER'),
    ('pct_start_within_100ms', 'start<=100ms'),
    ('word_match_rate', 'match'),
)


def load_manifest(path: Path) -> list[dict[str, Any]]:
    """The manifest's files; each names a recording, its corpus manifest, audio root and refs."""
    files = json.loads(path.read_text())['files']
    for entry in files:
        missing = {'recording_id', 'manifest', 'audio_root', 'refs'} - set(entry)
        if missing:
            raise SystemExit(f'{path}: entry {entry} lacks {sorted(missing)}')
    return cast(list[dict[str, Any]], files)


def plan_lines(files: list[dict[str, Any]]) -> list[str]:
    """One ``manifest root ids`` line per group, in first-seen order, then the ``refs`` lines."""
    groups: OrderedDict[tuple[str, str], list[str]] = OrderedDict()
    for e in files:
        groups.setdefault((e['manifest'], e['audio_root']), []).append(e['recording_id'])
    lines = [f'{m}\t{root}\t{",".join(ids)}' for (m, root), ids in groups.items()]
    lines += [f'refs\t{e["recording_id"]}\t{e["refs"]}' for e in files]
    return lines


def _one(directory: Path, pattern: str) -> Path | None:
    found = sorted(directory.glob(pattern))
    if len(found) > 1:
        raise SystemExit(f'{directory}: several {pattern} ({[p.name for p in found]})')
    return found[0] if found else None


def _json(path: Path | None) -> dict[str, Any] | None:
    return json.loads(path.read_text()) if path and path.is_file() else None


def _system_words(run: Path) -> dict[str, list[str]]:
    """Each recording's hypothesis words of a run's one system directory."""
    dirs = [d for d in run.iterdir() if d.is_dir() and d.name != 'windows'] if run.is_dir() else []
    if len(dirs) != 1:
        return {}
    out = {}
    for path in dirs[0].glob('*.json'):
        doc = json.loads(path.read_text())
        out[doc['recording_id']] = [w['w'] for w in doc['words']]
    return out


def _system_timed(run: Path, recording: str) -> list[tuple[str, float]] | None:
    """``(word, start)`` of one recording in a run's one system directory."""
    dirs = [d for d in run.iterdir() if d.is_dir() and d.name != 'windows'] if run.is_dir() else []
    path = dirs[0] / f'{recording}.json' if len(dirs) == 1 else None
    doc = _json(path)
    return None if doc is None else [(w['w'], float(w['start'])) for w in doc['words']]


def _window_spans(run: Path, recording: str) -> list[tuple[float, float]] | None:
    """Each dumped window's source span in seconds, first range start to last range end."""
    doc = _json(run / 'fw' / 'windows' / recording / 'windows.json')
    if doc is None:
        return None
    return [
        (w['ranges'][0][0] / SAMPLE_RATE, w['ranges'][-1][1] / SAMPLE_RATE) for w in doc['windows']
    ]


def _by_window(words: list[tuple[str, float]], spans: list[tuple[float, float]]) -> list[list]:
    """``words`` grouped by the window whose span is nearest each start."""
    out: list[list[tuple[str, float]]] = [[] for _ in spans]
    for word in words:
        t = word[1]
        k = min(range(len(spans)), key=lambda i: max(spans[i][0] - t, t - spans[i][1], 0.0))
        out[k].append(word)
    return out


def start_agreement(run: Path, recording: str) -> dict[str, int] | None:
    """Compare native word starts with faster-whisper's on windows of identical tokens.

    Returns the words compared, those within 20 ms and within 100 ms, and the windows
    compared. ``None`` unless both sides, their tokens and the window dump are there.
    """
    spans = _window_spans(run, recording)
    if spans is None:
        return None
    words: dict[str, list[tuple[str, float]]] = {}
    tokens: dict[str, dict[str, Any]] = {}
    for s in SIDES:
        side_words = _system_timed(run / s, recording)
        side_tokens = _json(_one(run / s, 'tokens.*.json')) if (run / s).is_dir() else None
        if not side_words or not side_tokens:
            return None
        words[s], tokens[s] = side_words, side_tokens
    toks = {s: tokens[s]['recordings'].get(recording, []) for s in SIDES}
    grouped = {s: _by_window(words[s], spans) for s in SIDES}
    out = {'words': 0, 'within_20ms': 0, 'within_100ms': 0, 'windows': 0}
    for k in range(len(spans)):
        same_tokens = k < len(toks['fw']) and k < len(toks['native'])
        if not same_tokens or toks['fw'][k] != toks['native'][k]:
            continue
        fw, native = grouped['fw'][k], grouped['native'][k]
        if [w for w, _ in fw] != [w for w, _ in native]:
            continue
        out['windows'] += 1
        for (_, a), (_, b) in zip(fw, native, strict=True):
            out['words'] += 1
            out['within_20ms'] += abs(a - b) <= FRAME_S + SLACK_S
            out['within_100ms'] += abs(a - b) <= NEAR_S + SLACK_S
    return out


def _agreement(run: Path, ids: list[str]) -> dict[str, float | int | None] | None:
    """Pooled shares of :func:`start_agreement` over ``ids``; ``None`` unless all ran."""
    parts = [start_agreement(run, rid) for rid in ids]
    if any(p is None for p in parts):
        return None
    n = sum(p['words'] for p in parts if p)
    share = (lambda key: sum(p[key] for p in parts if p) / n) if n else (lambda _key: None)
    return {'within_20ms': share('within_20ms'), 'within_100ms': share('within_100ms'), 'words': n}


def word_differences(a: list[str], b: list[str]) -> int:
    """Words in the non-matching blocks of a diff of ``a`` and ``b`` (the longer side of each)."""
    ops = difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in ops if tag != 'equal')


def token_differences(a: list[list[int]], b: list[list[int]]) -> int | None:
    """Windows whose tokens differ; ``None`` when the two sides decoded different window counts."""
    if len(a) != len(b):
        return None
    return sum(x != y for x, y in zip(a, b, strict=True))


def _token_diffs(tokens: dict[str, Any], ids: list[str]) -> int | None:
    """Windows with different tokens over ``ids``; ``None`` unless both sides decoded them all."""
    if not all(tokens[s] for s in SIDES):
        return None
    total = 0
    for rid in ids:
        diff = token_differences(
            tokens['fw']['recordings'].get(rid, []), tokens['native']['recordings'].get(rid, [])
        )
        if diff is None:
            return None
        total += diff
    return total


def _word_diffs(words: dict[str, dict[str, list[str]]], ids: list[str]) -> int | None:
    """Word differences over ``ids``; ``None`` unless both sides have every hypothesis."""
    total = 0
    for rid in ids:
        fw, native = words['fw'].get(rid), words['native'].get(rid)
        if fw is None or native is None:
            return None
        total += word_differences(fw, native)
    return total


def _metric(scores: dict[str, Any] | None, recording: str | None, key: str) -> float | None:
    if scores is None:
        return None
    block = scores['aggregate'] if recording is None else scores['recordings'].get(recording, {})
    return cast(float | None, block.get(key, {}).get('value'))


def summarize(run: Path, ids: list[str]) -> dict[str, Any]:
    """Every number of the table, per recording and ``total``."""
    scores = {s: _json(run / f'scores.{s}.json') for s in SIDES}
    timing = {
        s: _json(_one(run / s, 'timing.*.json')) if (run / s).is_dir() else None for s in SIDES
    }
    tokens = {
        s: _json(_one(run / s, 'tokens.*.json')) if (run / s).is_dir() else None for s in SIDES
    }
    words = {s: _system_words(run / s) for s in SIDES}
    walls = {s: {f['recording_id']: f for f in (timing[s] or {}).get('files', [])} for s in SIDES}
    rows: dict[str, Any] = {}
    for rid in [*ids, None]:
        row: dict[str, Any] = {}
        for key, _ in METRICS:
            row[key] = {s: _metric(scores[s], rid, key) for s in SIDES}
        row['rtf'] = {}
        for s in SIDES:
            scope = [rid] if rid else ids
            picked = [walls[s][i] for i in scope if i in walls[s]]
            audio = sum(f['audio_s'] for f in picked)
            full = len(picked) == len(scope)
            row['rtf'][s] = sum(f['wall_s'] for f in picked) / audio if full and audio else None
        scope = [rid] if rid else ids
        row['token_diff_windows'] = _token_diffs(tokens, scope)
        row['word_diffs'] = _word_diffs(words, scope)
        row['start_vs_fw'] = _agreement(run, scope)
        rows[rid or 'total'] = row
    return rows


def _cell(value: float | None, digits: int = 4) -> str:
    return '-' if value is None else f'{value:.{digits}f}'


def render(rows: dict[str, Any]) -> str:
    """The side-by-side table: each metric as ``fw | native``."""
    head = ['recording'] + [label for _, label in METRICS] + ['RTF', 'tok-diff win', 'word diffs']
    head.append('vs fw start 20ms | 100ms (words)')
    lines = []
    for rid, row in rows.items():
        cells = [rid]
        for key, _ in METRICS:
            cells.append(f'{_cell(row[key]["fw"])} | {_cell(row[key]["native"])}')
        cells.append(f'{_cell(row["rtf"]["fw"])} | {_cell(row["rtf"]["native"])}')
        cells.extend(
            '-' if row[key] is None else str(row[key])
            for key in ('token_diff_windows', 'word_diffs')
        )
        agree = row['start_vs_fw']
        cells.append(
            '-'
            if agree is None
            else f'{_cell(agree["within_20ms"])} | {_cell(agree["within_100ms"])} ({agree["words"]})'
        )
        lines.append(cells)
    widths = [max(len(r[i]) for r in [head, *lines]) for i in range(len(head))]
    fmt = '  '.join(f'{{:<{w}}}' for w in widths)
    out = [fmt.format(*head), fmt.format(*['-' * w for w in widths])]
    out += [fmt.format(*r) for r in lines]
    out.append('each cell: faster-whisper | ot-whisper; "-" = not run or not comparable')
    out.append(
        "vs fw start: ot-whisper word starts within 20 ms | 100 ms of faster-whisper's, "
        'identical-token windows (acceptance: >= 0.95 within 20 ms)'
    )
    return '\n'.join(out)


def main(argv: list[str] | None = None) -> int:
    """Run the chosen baseline-3 subcommand and return the exit status."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('plan', help='faster-whisper call groups and reference links')
    p.add_argument('--manifest', type=Path, required=True)
    t = sub.add_parser('table', help='side-by-side table of a run directory')
    t.add_argument('--manifest', type=Path, required=True)
    t.add_argument('--out', type=Path, required=True, help='the run directory')
    a = ap.parse_args(argv)
    files = load_manifest(a.manifest)
    if a.cmd == 'plan':
        print('\n'.join(plan_lines(files)))
        return 0
    rows = summarize(a.out, [e['recording_id'] for e in files])
    (a.out / 'summary.json').write_text(json.dumps(rows, indent=2) + '\n')
    print(render(rows))
    return 0


if __name__ == '__main__':
    sys.exit(main())
