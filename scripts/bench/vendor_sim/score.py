#!/usr/bin/env python3
r"""Score the vendor-turn experiment (SX-4, plan section 5.5): rows E-1 to E-6 and E-9, the ROC, alignment.

    backend/venv/bin/python scripts/bench/vendor_sim/score.py curve --set xs8 --turn-key d9afb5fdf1d8df9b \
        --speaker-key 5d5e9edd98fa7e30 --out benchmark/results/v080/sx4/DATE/e9/
    backend/venv/bin/python scripts/bench/vendor_sim/score.py check --set xs8 --vendor-key KEY=room:A+B ... --out DIR
    backend/venv/bin/python scripts/bench/vendor_sim/score.py proxy --set xs8 --turn-key d9afb5fdf1d8df9b --out DIR
    backend/venv/bin/python scripts/bench/vendor_sim/score.py match --set xs8 --vendor-key KEY \
        --baseline 7af9b7dc8fba0d96 --enrol-key 5d5e9edd98fa7e30 [--gender-head HEAD] --out DIR
    backend/venv/bin/python scripts/bench/vendor_sim/score.py transcript --hyp HYP_DIR --ref REF_DIR --mode word --out DIR
    backend/venv/bin/python scripts/bench/vendor_sim/score.py fallback --timelines DIR --hyp HYP_DIR --ref REF_DIR --out DIR
    backend/venv/bin/python scripts/bench/vendor_sim/score.py align --timelines DIR --hyp HYP_DIR --out DIR

Each command writes ``<out>/<name>.score.json`` (``ot-parity-score/v1``; the bars are the ``sx4.*``
rules of ``docs/results/benchmark-corpus/parity_thresholds.json``, gated with ``parity_gate.py --family
voiceprint --key-prefix sx4.``) and a ``<name>.detail.json`` of rows for the git-ignored
``benchmark/results``. Commands that read the bank run its verify first and read nothing else. A key
with no file yet is a pending leg (SX-L4): exit 3 and the missing key named. Exit codes: 0 done, 1 a
refusal, 2 bad input, 3 pending leg.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from parity.build_word_refs import DATASETS
from parity.cli_common import InputError, load_pairs
from parity.report import dumps, score_document
from parity.schema import SchemaError, load_hypotheses
from speaker_bank import catalog as catalog_mod
from speaker_bank import store
from speaker_bank.cli import add_bank_options
from speaker_bank.errors import BankError
from speaker_bank.paths import MissingKeyDataError

from vendor_sim import bankio, rows_bank, rows_text
from vendor_sim.model import load_timeline

PENDING_EXIT = 3


def _write(out: Path, name: str, doc: dict[str, Any], detail: Any) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / f'{name}.score.json').write_text(dumps(doc), encoding='utf-8')
    (out / f'{name}.detail.json').write_text(
        json.dumps(detail, indent=1, sort_keys=True) + '\n', encoding='utf-8'
    )
    print(f'wrote {out / (name + ".score.json")}')


def _bank(args: argparse.Namespace, key_ids: list[str]) -> tuple[store.Layout, list[Any]]:
    layout = store.Layout((args.root or store.default_root()).resolve())
    recs = catalog_mod.resolve_set(
        args.set, catalog_mod.load_sets(args.sets), catalog_mod.load_catalog()
    )
    bankio.verify_bank(layout, args.manifest, args.keys, key_ids, sorted({r.dataset for r in recs}))
    return layout, recs


def _vendor_keys(args: argparse.Namespace) -> dict[str, str]:
    pairs = [spec.partition('=') for spec in args.vendor_key]
    return {key: recipe or key for key, _, recipe in pairs}


def cmd_curve(args: argparse.Namespace) -> int:
    """Score the E-9 voiceprint curve over probe durations and draws."""
    layout, recs = _bank(args, [args.turn_key, args.speaker_key])
    agg, detail = rows_bank.row_e9(
        layout, args.turn_key, args.speaker_key, recs, args.durations, args.draws, args.seed
    )
    _write(args.out, 'e9', score_document('voiceprint', 'sx4-e9', agg, {}, {}), detail)
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    """Score the E-4 multi-voice check for the vendor keys."""
    keys = _vendor_keys(args)
    layout, recs = _bank(args, list(keys))
    agg, detail = rows_bank.row_e4(layout, keys, recs, args.fpr_cap)
    _write(args.out, 'e4', score_document('voiceprint', 'sx4-e4', agg, {}, {}), detail)
    return 0


def cmd_proxy(args: argparse.Namespace) -> int:
    """Score the E-4 proxy check built from the turn key."""
    layout, recs = _bank(args, [args.turn_key])
    agg, detail = rows_bank.row_e4_proxy(layout, args.turn_key, recs, args.fpr_cap, args.probes)
    _write(args.out, 'e4proxy', score_document('voiceprint', 'sx4-e4-proxy', agg, {}, {}), detail)
    return 0


def cmd_match(args: argparse.Namespace) -> int:
    """Score the E-1 to E-3 voiceprint matching rows (E-3 with a gender head) for one vendor key."""
    (key,) = _vendor_keys(args)
    layout, recs = _bank(args, [key, args.baseline.partition(':')[0], args.enrol_key])
    agg: dict[str, Any] = {}
    detail: dict[str, Any] = {}
    steps = [
        ('e1', rows_bank.row_e1(layout, key, args.baseline, recs, args.min_speech_s)),
        (
            'e2',
            rows_bank.row_e2(layout, key, args.baseline, args.enrol_key, recs, args.min_speech_s),
        ),
    ]
    if args.gender_head:
        from gender_head import data

        bank = data.BankPaths(layout, args.manifest, args.keys)
        steps.append(
            ('e3', rows_bank.row_e3(layout, key, args.gender_head, recs, args.min_speech_s, bank))
        )
    for name, (rows, extra) in steps:
        agg.update(rows)
        detail[name] = extra
    _write(
        args.out,
        f'match_{key[:8]}',
        score_document('voiceprint', f'sx4-match-{key[:8]}', agg, {}, {}),
        detail,
    )
    return 0


def _pairs(args: argparse.Namespace) -> Any:
    return load_pairs(args.hyp, args.ref, args.recordings)[1]


def cmd_transcript(args: argparse.Namespace) -> int:
    """Score the E-6 transcript attribution rows in the chosen mode."""
    if args.mode == 'cue' and not args.cues:
        raise InputError('--mode cue needs --cues')
    pipeline = load_hypotheses(args.pipeline_hyp) if args.pipeline_hyp else None
    agg, per, regions = rows_text.row_e6(_pairs(args), args.mode, args.cues, pipeline)
    _write(
        args.out,
        f'e6_{args.mode}',
        score_document('asr', f'sx4-e6-{args.mode}', agg, per, regions),
        {},
    )
    return 0


def _timelines(directory: Path) -> dict[str, Any]:
    return {
        str(p.relative_to(directory)): load_timeline(p)
        for p in sorted(directory.rglob('*.timeline.json'))
    }


def cmd_fallback(args: argparse.Namespace) -> int:
    """Score the E-5 fallback rows against the reference RTTMs."""
    timelines = _timelines(args.timelines)
    pairs = _pairs(
        argparse.Namespace(
            hyp=args.hyp,
            ref=args.ref,
            recordings=','.join(sorted({t.recording_id for t in timelines.values()})),
        )
    )
    agg = rows_text.row_e5(timelines, pairs, args.rttm_root)
    _write(
        args.out,
        'e5',
        score_document('diar', 'sx4-e5', agg, {}, {}),
        {'timelines': sorted(timelines)},
    )
    return 0


def cmd_align(args: argparse.Namespace) -> int:
    """Score the timeline alignment offsets of each vendor timeline."""
    timelines = _timelines(args.timelines)
    pairs = _pairs(
        argparse.Namespace(
            hyp=args.hyp,
            ref=args.ref,
            recordings=','.join(sorted({t.recording_id for t in timelines.values()})),
        )
    )
    detail = {
        name: rows_text.row_align(t, pairs[t.recording_id][1]) for name, t in timelines.items()
    }
    offsets = [abs(d['offset']['offset_s']) for d in detail.values()]
    agg = {
        'align.max_abs_offset_s': {'value': max(offsets) if offsets else None, 'n': len(offsets)}
    }
    _write(args.out, 'align', score_document('diar', 'sx4-align', agg, {}, {}), detail)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command line parser with one subcommand per scoring row."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    add_bank_options(ap)
    sub = ap.add_subparsers(dest='cmd', required=True)

    def command(name: str, func: Any, help_: str, bank: bool) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_)
        p.add_argument('--out', type=Path, required=True)
        if bank:
            p.add_argument('--set', default='xs8')
        p.set_defaults(func=func)
        return p

    curve = command('curve', cmd_curve, 'E-9: matching accuracy against seconds of speech', True)
    curve.add_argument('--turn-key', required=True)
    curve.add_argument('--speaker-key', required=True)
    curve.add_argument('--durations', type=float, nargs='+', default=list(rows_bank.DURATIONS))
    curve.add_argument('--draws', type=int, default=20)
    curve.add_argument('--seed', type=int, default=1)
    check = command('check', cmd_check, 'E-4: multi-voice statistics, ROC and rule', True)
    check.add_argument('--vendor-key', nargs='+', required=True, help='KEY=recipe, one per recipe')
    check.add_argument('--fpr-cap', type=float, default=0.05)
    proxy = command(
        'proxy', cmd_proxy, 'E-4 proxy from the reference turn vectors (before SX-L4)', True
    )
    proxy.add_argument('--turn-key', required=True)
    proxy.add_argument('--fpr-cap', type=float, default=0.05)
    proxy.add_argument('--probes', type=int, default=12)
    match = command('match', cmd_match, 'E-1, E-2 and (with a head) E-3 for one vendor key', True)
    match.add_argument('--vendor-key', nargs=1, required=True)
    match.add_argument('--baseline', required=True, help='KEY[:pooling] of the full diarization')
    match.add_argument(
        '--enrol-key', required=True, help='speaker key the profiles are enrolled from'
    )
    match.add_argument('--min-speech-s', type=float, default=10.0)
    match.add_argument('--gender-head', type=Path)
    for name, func, text in (
        ('transcript', cmd_transcript, 'E-6: a vendor transcript assigned to our turns'),
        ('fallback', cmd_fallback, 'E-5: hybrid DER after the fallback'),
        ('align', cmd_align, 'vendor-to-our speaker mapping and clock offset'),
    ):
        p = command(name, func, text, False)
        p.add_argument('--hyp', type=Path, required=True, help='ot-parity-hyp/v1 file or directory')
        p.add_argument('--ref', type=Path, required=True, help='ot-parity-ref/v1 file or directory')
        p.add_argument('--recordings')
        if name == 'transcript':
            p.add_argument('--mode', choices=('word', 'cue'), default='word')
            p.add_argument(
                '--cues', type=Path, help='directory of <recording>.cues.json (mode cue)'
            )
            p.add_argument(
                '--pipeline-hyp',
                type=Path,
                help='our own pipeline hypotheses: the like-for-like WSER',
            )
        else:
            p.add_argument('--timelines', type=Path, required=True)
            if name == 'fallback':
                p.add_argument('--rttm-root', type=Path, default=DATASETS)
    return ap


def main(argv: list[str] | None = None) -> int:
    """Run the command line, mapping missing key data and bank errors to exit codes."""
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except MissingKeyDataError as exc:
        print(f'score: pending leg SX-L4: {exc}', file=sys.stderr)
        return PENDING_EXIT
    except BankError as exc:
        print(f'score: {exc}', file=sys.stderr)
        return 1
    except (InputError, SchemaError, OSError, ValueError, KeyError) as exc:
        print(f'score: {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
