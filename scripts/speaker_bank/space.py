#!/usr/bin/env python3
r"""The voiceprint-space study (SX-3): are all stored voiceprints comparable?

Per-speaker cosine between two paths (``compare``: rows S-2, S-3, S-4), separation of
participants across paths (``separation``: S-5) and enrol-and-query decision parity under the
app's two bands (``decisions``: S-6). A path is ``KEY`` or ``KEY:pooling`` (``paths.py``). Every
command runs ``bank.py verify`` on the keys it reads first, computes nothing new and writes
``ot-parity-score/v1`` (aggregate metrics) plus a ``.speakers.json`` of per-speaker rows, which
belongs in the git-ignored ``benchmark/results``.

    backend/venv/bin/python scripts/speaker_bank/space.py compare --set b3 \\
        --a a0851d95e15795e9:pa --b a0851d95e15795e9:pb --row S-2 --out benchmark/results/v080/sx3/DATE/
    backend/venv/bin/python scripts/speaker_bank/space.py separation --set b3 --paths K1 K2 K3 --out DIR
    backend/venv/bin/python scripts/speaker_bank/space.py decisions --set xs8 --paths K1 K2 --out DIR

Global options (--root, --manifest, --keys, --sets) come before the command. Exit codes: 0 done,
1 a refusal (verify failed, not the voiceprint space), 3 a key has no file yet (a pending leg).
"""

from __future__ import annotations

import argparse
import itertools
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from parity.report import metric, percentile, score_document

from speaker_bank import catalog as catalog_mod
from speaker_bank import store
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError
from speaker_bank.paths import MissingKeyData, Speaker, VoicePath, check_same_space, load_path

# core/constants.py SPEAKER_CONFIDENCE_HIGH / _MEDIUM, restated (the app cannot be imported on the
# host); ``test_speaker_bank_space.py`` parses the constants and asserts they are equal.
BAND_HIGH = 0.75
BAND_MEDIUM = 0.50
PENDING_EXIT = 3


def band(cosine: float) -> str:
    """The app's confidence band of a match cosine."""
    return 'HIGH' if cosine >= BAND_HIGH else 'MEDIUM' if cosine >= BAND_MEDIUM else 'LOW'


def _ok(s: Speaker, min_speech_s: float, min_purity: float) -> bool:
    return s.speech_s >= min_speech_s and s.purity >= min_purity


def _dominant(path: VoicePath) -> dict[tuple[str, str], Speaker]:
    """The speaker with most speech per (recording, participant): the one a participant maps to."""
    best: dict[tuple[str, str], Speaker] = {}
    for s in path.speakers:
        if s.participant is None:
            continue
        key = (s.recording, s.participant)
        if key not in best or s.speech_s > best[key].speech_s:
            best[key] = s
    return best


def _pairs(a: VoicePath, b: VoicePath, mode: str) -> tuple[list[tuple[Speaker, Speaker]], int]:
    """Speaker pairs between two paths and the number of A participants with no B partner.

    ``label`` pairs the same system speaker of one diarization run (two poolings of one chunk
    key); ``participant`` pairs the speaker each side maps to the same reference participant.
    """
    if mode == 'auto':
        mode = 'label' if a.key_id == b.key_id else 'participant'
    if mode == 'label':
        by_label = {(s.recording, s.label): s for s in b.speakers}
        pairs = [
            (s, by_label[(s.recording, s.label)])
            for s in a.speakers
            if (s.recording, s.label) in by_label
        ]
        return pairs, len(a.speakers) - len(pairs)
    dom_a, dom_b = _dominant(a), _dominant(b)
    shared = sorted(dom_a.keys() & dom_b.keys())
    return [(dom_a[k], dom_b[k]) for k in shared], len(dom_a) - len(shared)


def _cos(x: Speaker, y: Speaker) -> float:
    return float(np.dot(x.vector, y.vector))


def compare(
    a: VoicePath,
    b: VoicePath,
    *,
    min_speech_s: float = 30.0,
    min_purity: float = 0.0,
    pair: str = 'auto',
) -> dict[str, Any]:
    """Same-speaker cosine between two paths: min, p1 and mean over eligible pairs, plus all pairs."""
    pairs, unpaired = _pairs(a, b, pair)
    every = [_cos(x, y) for x, y in pairs]
    kept = [
        _cos(x, y)
        for x, y in pairs
        if _ok(x, min_speech_s, min_purity) and _ok(y, min_speech_s, min_purity)
    ]
    return {
        'pair_min_cosine': metric(min(kept) if kept else None, len(kept)),
        'pair_p1_cosine': metric(percentile(kept, 1), len(kept)),
        'pair_mean_cosine': metric(float(np.mean(kept)) if kept else None, len(kept)),
        'pair_all_min_cosine': metric(min(every) if every else None, len(every)),
        'pair_unpaired': metric(unpaired, len(pairs) + unpaired),
    }


def separation(
    a: VoicePath, b: VoicePath, *, min_speech_s: float = 30.0, min_purity: float = 0.7
) -> dict[str, Any]:
    """S-5: every same-participant cosine against every different-participant cosine (a margin)."""
    same_path = (a.key_id, a.pooling) == (b.key_id, b.pooling)
    xs = [s for s in a.speakers if s.participant and _ok(s, min_speech_s, min_purity)]
    ys = [s for s in b.speakers if s.participant and _ok(s, min_speech_s, min_purity)]
    same, diff = [], []
    for x, y in itertools.product(xs, ys):
        if same_path and (x.recording, x.label) == (y.recording, y.label):
            continue
        (same if x.participant == y.participant else diff).append(_cos(x, y))
    margin = min(same) - max(diff) if same and diff else None
    return {
        'sep_same_min': metric(min(same) if same else None, len(same)),
        'sep_diff_max': metric(max(diff) if diff else None, len(diff)),
        'sep_margin': metric(margin, len(same) + len(diff)),
    }


def _profile(speakers: list[Speaker]) -> np.ndarray:
    mean = np.mean([s.vector for s in speakers], axis=0)
    return np.asarray(mean / np.linalg.norm(mean))


def decisions(
    paths: list[VoicePath], *, min_speech_s: float = 30.0, min_purity: float = 0.7
) -> dict[str, Any]:
    """S-6: enrol each participant with path X from the other meetings, query a meeting with Y.

    Over every ordered pair (X, Y) of ``paths``, the top-1 identity and its band must be the same
    and the cosine to the participant's own profile must move by no more than 0.03.
    """
    dom = [
        {k: s for k, s in _dominant(p).items() if _ok(s, min_speech_s, min_purity)} for p in paths
    ]
    recordings = sorted({r for d in dom for r, _ in d})
    queries = mismatches = 0
    worst = 0.0
    rows: list[dict[str, Any]] = []
    for held in recordings:
        others = [r for r in recordings if r != held]
        profiles: list[dict[str, np.ndarray]] = []
        for d in dom:
            groups: dict[str, list[Speaker]] = defaultdict(list)
            for (rec, person), s in d.items():
                if rec in others:
                    groups[person].append(s)
            profiles.append({q: _profile(v) for q, v in groups.items()})
        candidates = sorted(set.intersection(*(set(p) for p in profiles))) if profiles else []
        for person in candidates:
            if not all((held, person) in d for d in dom):
                continue
            queries += 1
            outcomes, own = set(), []
            for x, y in itertools.product(range(len(paths)), repeat=2):
                query = dom[y][(held, person)].vector
                scores = {q: float(query @ profiles[x][q]) for q in candidates}
                top = max(candidates, key=lambda q: (scores[q], q))
                outcomes.add((top, band(scores[top])))
                own.append(scores[person])
            spread = max(own) - min(own)
            worst = max(worst, spread)
            mismatches += len(outcomes) > 1
            rows.append(
                {
                    'held_out': held, 'participant': person, 'outcomes': sorted(map(list, outcomes)),
                    'own_cosine_spread': round(spread, 6),
                }
            )  # fmt: skip
    return {
        'n_queries': metric(queries, queries),
        'decision_mismatches': metric(mismatches, queries),
        'max_abs_delta_cosine': metric(worst if queries else None, queries),
        '_rows': rows,
    }


# -- command line -----------------------------------------------------------------------------


def _verify(
    args: argparse.Namespace, layout: store.Layout, specs: list[str], recs: list[Recording]
) -> None:
    prefixes = [f'sets/{spec.partition(":")[0]}/' for spec in specs]
    prefixes += [f'labels/{d}/' for d in sorted({r.dataset for r in recs})]
    problems = store.verify(layout, args.manifest, args.keys, prefixes=tuple(prefixes))
    if problems:
        raise BankError('the bank differs from its manifest: ' + '; '.join(problems))


def _write(out: Path, name: str, doc: dict[str, Any], detail: Any) -> None:
    out.mkdir(parents=True, exist_ok=True)
    safe = name.replace(':', '_').replace('/', '_')
    (out / f'{safe}.score.json').write_text(json.dumps(doc, indent=2, sort_keys=True) + '\n')
    (out / f'{safe}.speakers.json').write_text(json.dumps(detail, indent=1, sort_keys=True) + '\n')
    print(f'wrote {out / (safe + ".score.json")}')


def _per_recording(
    a: VoicePath, b: VoicePath, args: argparse.Namespace
) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for rec in sorted(set(a.recordings) & set(b.recordings)):
        sub_a = VoicePath(*(*_head(a), tuple(s for s in a.speakers if s.recording == rec)))
        sub_b = VoicePath(*(*_head(b), tuple(s for s in b.speakers if s.recording == rec)))
        out[rec] = {
            k: v
            for k, v in compare(sub_a, sub_b, min_speech_s=args.min_speech_s, min_purity=args.min_purity, pair=args.pair).items()
            if k in ('pair_min_cosine', 'pair_all_min_cosine')
        }  # fmt: skip
    return out


def _head(p: VoicePath) -> tuple[Any, ...]:
    return (p.name, p.key_id, p.pooling, p.producer, p.kind, p.model)


def _cmd_compare(args: argparse.Namespace, layout: store.Layout, recs: list[Recording]) -> int:
    a, b = (load_path(layout, spec, recs) for spec in (args.a, args.b))
    note = check_same_space(a, b)
    agg = compare(
        a,
        b,
        min_speech_s=args.min_speech_s,
        min_purity=args.min_purity,
        pair=args.pair,
    )
    agg.update(
        separation(a, b, min_speech_s=args.min_speech_s, min_purity=max(args.min_purity, 0.7))
    )
    name = f'{args.row}-{a.name}-vs-{b.name}'.strip('-')
    pairs, _ = _pairs(a, b, args.pair)
    detail = {
        'row': args.row, 'a': a.name, 'b': b.name, 'space_note': note,
        'min_speech_s': args.min_speech_s, 'min_purity': args.min_purity,
        'pairs': [
            {'recording': x.recording, 'a': x.label, 'b': y.label, 'participant': x.participant,
             'speech_s': [x.speech_s, y.speech_s], 'purity': [x.purity, y.purity],
             'cosine': round(_cos(x, y), 6)}
            for x, y in pairs
        ],
    }  # fmt: skip
    _write(
        args.out,
        name,
        score_document('voiceprint', name, agg, _per_recording(a, b, args), {}),
        detail,
    )
    return 0


def _cmd_separation(args: argparse.Namespace, layout: store.Layout, recs: list[Recording]) -> int:
    loaded = [load_path(layout, spec, recs) for spec in args.paths]
    agg: dict[str, Any] = {}
    detail: list[dict[str, Any]] = []
    worst: float | None = None
    for a, b in itertools.combinations_with_replacement(loaded, 2):
        check_same_space(a, b)
        sep = separation(a, b, min_speech_s=args.min_speech_s, min_purity=args.min_purity)
        margin = sep['sep_margin']['value']
        detail.append({'a': a.name, 'b': b.name, **sep})
        if margin is not None:
            worst = margin if worst is None else min(worst, margin)
    n = sum(d['sep_margin']['n'] for d in detail)
    agg['sep_margin'] = metric(worst, n)
    agg['sep_path_pairs'] = metric(len(detail), len(detail))
    name = f'{args.row}-separation'.strip('-')
    _write(args.out, name, score_document('voiceprint', name, agg, {}, {}), detail)
    return 0


def _cmd_decisions(args: argparse.Namespace, layout: store.Layout, recs: list[Recording]) -> int:
    loaded = [load_path(layout, spec, recs) for spec in args.paths]
    for a, b in itertools.combinations(loaded, 2):
        check_same_space(a, b)
    out = decisions(loaded, min_speech_s=args.min_speech_s, min_purity=args.min_purity)
    rows = out.pop('_rows')
    name = f'{args.row}-decisions'.strip('-')
    _write(args.out, name, score_document('voiceprint', name, out, {}, {}), rows)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser with one subcommand per study."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument('--root', type=Path)
    ap.add_argument('--manifest', type=Path, default=store.DEFAULT_MANIFEST)
    ap.add_argument('--keys', type=Path, default=store.DEFAULT_KEYS)
    ap.add_argument('--sets', type=Path, default=catalog_mod.DEFAULT_SETS)
    sub = ap.add_subparsers(dest='cmd', required=True)

    def common(p: argparse.ArgumentParser, purity: float) -> None:
        p.add_argument('--set', default='b3')
        p.add_argument('--row', default='', help='row label of the plan (S-2 ... S-6)')
        p.add_argument('--min-speech-s', type=float, default=30.0)
        p.add_argument('--min-purity', type=float, default=purity)
        p.add_argument('--out', type=Path, required=True)

    cmp_ = sub.add_parser('compare', help='same-speaker cosine of two paths, plus their separation')
    common(cmp_, 0.0)
    cmp_.add_argument('--a', required=True)
    cmp_.add_argument('--b', required=True)
    cmp_.add_argument('--pair', choices=('auto', 'label', 'participant'), default='auto')
    cmp_.set_defaults(func=_cmd_compare, specs=lambda a: [a.a, a.b])

    sep = sub.add_parser('separation', help='S-5 over every pair of paths')
    common(sep, 0.7)
    sep.add_argument('--paths', nargs='+', required=True)
    sep.set_defaults(func=_cmd_separation, specs=lambda a: a.paths)

    dec = sub.add_parser('decisions', help='S-6 enrol-and-query decision parity')
    common(dec, 0.7)
    dec.add_argument('--paths', nargs='+', required=True)
    dec.set_defaults(func=_cmd_decisions, specs=lambda a: a.paths)
    return ap


def main(argv: list[str] | None = None, catalog: dict[str, Recording] | None = None) -> int:
    """Run the chosen study, reporting a missing key set as a pending leg."""
    args = build_parser().parse_args(argv)
    root = (args.root or store.default_root()).resolve()
    layout = store.Layout(root)
    try:
        cat = catalog if catalog is not None else catalog_mod.load_catalog()
        recs = catalog_mod.resolve_set(args.set, catalog_mod.load_sets(args.sets), cat)
        _verify(args, layout, args.specs(args), recs)
        return int(args.func(args, layout, recs))
    except MissingKeyData as exc:
        print(f'space: pending leg: {exc}', file=sys.stderr)
        return PENDING_EXIT
    except BankError as exc:
        print(f'space: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
