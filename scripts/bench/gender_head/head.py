#!/usr/bin/env python3
"""Train, evaluate and export the voiceprint gender head (SX-1, plan section 2).

    backend/venv/bin/python scripts/bench/gender_head/head.py train    --out RUN_DIR
    backend/venv/bin/python scripts/bench/gender_head/head.py evaluate --run RUN_DIR [--audio-outputs outputs.json] ...
    backend/venv/bin/python scripts/bench/gender_head/head.py export   --run RUN_DIR --assets-dir DIR

Vectors come only from the speaker bank's verified exports (never recomputed). When a recording
has no vectors yet the command exits 3 and names the ``run-bank.sh`` leg the coordinator runs.
RUN_DIR lives under ``benchmark/results/v080/sx1/<date>/`` (git-ignored); aggregates go to
``docs/results/benchmarks/v080/sx1/<date>.{json,md}``. AMI and ICSI are CC BY 4.0
(``/mnt/nas/datasets/speech/README.md``).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from parity.report import dumps, score_document
from speaker_bank import store
from speaker_bank.errors import BankError

from gender_head import audio_model, data, evaluate, model, pipeline, render, train

EXIT_PENDING = 3
SYSTEM = 'sx1-gender-head'
LICENCE = 'CC-BY-4.0'


def _bank(args: argparse.Namespace) -> data.BankPaths:
    return data.BankPaths(store.Layout((args.root or store.default_root()).resolve()))


def _write(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def cmd_train(args: argparse.Namespace) -> int:
    """Fit the split head on the train side, early-stopped on dev, and save it with its report."""
    corpus = pipeline.load_corpus(_bank(args))
    head, report = train.fit_split_head(
        corpus.turns.on_side('train'), corpus.turns.on_side('dev'), corpus.fingerprint
    )
    model.save_head(head, args.out / 'split_head.safetensors')
    _write(
        args.out / 'train.json',
        {
            **report,
            'keys': corpus.key_ids,
            'attribute_sha256': corpus.attribute_sha256,
            'fingerprint': corpus.fingerprint.as_dict(),
            'split': pipeline.split_summary(corpus),
        },
    )
    _write(args.out / 'split.json', {'sides': corpus.split.sides})
    print(f'trained: C={report["c"]}, {report["train_vectors"]} train vectors; wrote {args.out}')
    return 0


def _v070_labels(args: argparse.Namespace) -> dict[tuple[str, str], str]:
    if not args.v070_speaker_json:
        return {}
    by_media = dict(item.split('=') for item in args.v070_media_map.split(','))
    rows = json.loads(args.v070_speaker_json.read_text(encoding='utf-8'))
    letter = {'male': 'M', 'female': 'F'}
    return {
        (by_media[str(r['media_file_id'])], r['name']): letter[r['predicted_gender']]
        for r in rows
        if r.get('predicted_gender') in letter and str(r['media_file_id']) in by_media
    }


def cmd_evaluate(args: argparse.Namespace) -> int:
    """Score the saved head on the held-out sets and write the aggregate and detail documents."""
    bank = _bank(args)
    corpus = pipeline.load_corpus(bank)
    head = model.load_head(args.run / 'split_head.safetensors')
    fp = corpus.fingerprint
    audio = audio_model.load_outputs(args.audio_outputs) if args.audio_outputs else None
    aggregate: dict[str, Any] = {}
    detail: dict[str, Any] = {'pending': [], 'assumed_same_space': list(args.same_space or [])}
    sets = {
        'ami_test': evaluate.score_pairs(head, corpus.speakers.on_side('test'), fp),
        'icsi': evaluate.score_pairs(head, corpus.speakers.on_side('cross'), fp),
    }
    for name, results in sets.items():
        aggregate |= evaluate.head_only_metrics(name, results)
        if audio:
            aggregate |= evaluate.audio_comparison(name, results, audio)
    pooled = sets['ami_test'] + sets['icsi']
    aggregate |= evaluate.pooled_calibration(pooled, audio)
    turns = corpus.turns.on_side('test', 'cross')
    aggregate |= evaluate.turn_vote_agreement(head, turns, pooled)
    if audio:
        agg, buckets = evaluate.bucket_comparison(head, turns, audio, fp)
        aggregate |= agg
        detail['buckets'] = buckets
    else:
        detail['pending'].append(
            'SX-L1: audio model on ami-test16 and icsi-s8 (G-1, G-3, G-4, G-6)'
        )
    detail['pending'] += [
        'G-2 on rust-speakrs centroids: BK-2 and its extension',
        'G-7: criterion bench (lane sx1-b)',
        'G-8: clustering with RC-1 score_cluster_parity.py',
    ]
    for key_id in args.same_space or []:
        _operating_rows(args, bank, head, fp, key_id, audio, aggregate, detail)
    doc = score_document('model', SYSTEM, aggregate, {}, {})
    doc['detail'] = detail
    doc['reliability'] = {
        'pooled_head': render.reliability_rows(pooled),
    }
    args.run.mkdir(parents=True, exist_ok=True)
    (args.run / 'scores.json').write_text(dumps(doc), encoding='utf-8')
    (args.run / 'pairs.jsonl').write_bytes(
        store.dump_jsonl([{'set': n, **render.pair_row(r)} for n, rs in sets.items() for r in rs])
    )
    if args.aggregate_dir:
        render.write_aggregate(args.aggregate_dir, args.date, doc)
    print(f'evaluated: wrote {args.run / "scores.json"}')
    return 0


def _operating_rows(
    args: argparse.Namespace,
    bank: data.BankPaths,
    head: model.GenderHead,
    fp: model.Fingerprint,
    key_id: str,
    audio: dict[tuple[str, str], audio_model.AudioSpeaker] | None,
    aggregate: dict[str, Any],
    detail: dict[str, Any],
) -> None:
    """G-2 and G-5 on a system producer's speaker key, which the coordinator vouches is in the space."""
    from speaker_bank import catalog

    doc = json.loads(data.read_pinned(bank, bank.layout.key_json(key_id)))
    ident = doc['identity']
    if ident['kind'] != 'speaker' or ident['producer'] == 'reference':
        raise BankError(f'--same-space {key_id}: expected a system producer speaker key')
    recs = catalog.resolve_set(args.operating_set, catalog.load_sets(), catalog.load_catalog())
    vectors = data.load_vectors(bank, key_id, recs, doc)
    if vectors.missing:
        detail['pending'].append(f'{key_id}: no vectors for {vectors.missing}')
    sex_of = _all_sex(bank)
    lab = train.label_rows(vectors.x, vectors.rows, sex_of, None)
    prefix = ident['producer']
    for k, v in evaluate.operating_point(head, lab, audio, fp).items():
        aggregate[f'{prefix}.{k}'] = v
    v070 = _v070_labels(args)
    if v070:
        agg, rows = evaluate.baseline3(head, lab, v070, fp)
        aggregate |= agg
        detail['baseline3'] = rows


def _all_sex(bank: data.BankPaths) -> dict[str, str]:
    sex_of = dict(evaluate.ACCEPTANCE_SEX)
    for dataset in pipeline.DATASETS:
        rows = [
            json.loads(line)
            for line in data.read_pinned(bank, bank.layout.attributes(dataset))
            .decode()
            .splitlines()
        ]
        sex_of.update({r['participant_id']: r['sex'] for r in rows if r['sex'] is not None})
    return sex_of


def cmd_export(args: argparse.Namespace) -> int:
    """Fit the final head on every side and export it as a packaged asset."""
    corpus = pipeline.load_corpus(_bank(args))
    run = json.loads((args.run / 'train.json').read_text(encoding='utf-8'))
    scores_path = args.run / 'scores.json'
    scores = json.loads(scores_path.read_text(encoding='utf-8'))
    abstain = float(args.abstain_below_s)
    head, report = train.fit_final_head(
        corpus.turns.on_side('train', 'dev', 'test', 'cross'), run['c'], corpus.fingerprint, abstain
    )
    asset = args.assets_dir / 'gender_head_v1.safetensors'
    model.save_head(head, asset)
    card = {
        'schema': 'ot-gender-head-card/v1',
        'licence': LICENCE,
        'credits': [
            'AMI Meeting Corpus (Carletta et al., 2005), University of Edinburgh, CC BY 4.0',
            'ICSI Meeting Corpus (Janin et al., 2003), CC BY 4.0',
            'WeSpeaker ResNet34-LM (pyannote/wespeaker-voxceleb-resnet34-LM, CC-BY-4.0)',
            'pyannote speaker-diarization-community-1 (CC-BY-4.0)',
        ],
        'limits': 'binary labels; adult meeting speech in English; not validated on children',
        'fingerprint': corpus.fingerprint.as_dict(),
        'keys': corpus.key_ids,
        'attribute_sha256': corpus.attribute_sha256,
        'fit': report,
        'held_out': {
            'scores_sha256': store.sha256_file(scores_path),
            'aggregate': scores['aggregate'],
        },
        'weights_sha256': store.sha256_file(asset),
    }
    _write(args.assets_dir / 'gender_head_v1.json', card)
    print(f'exported {asset}')
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser with one subcommand per stage."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument(
        '--root', type=Path, help='bank root (default: <main checkout>/benchmark/speaker_bank)'
    )
    sub = ap.add_subparsers(dest='cmd', required=True)
    tr = sub.add_parser('train')
    tr.add_argument('--out', type=Path, required=True)
    tr.set_defaults(func=cmd_train)
    ev = sub.add_parser('evaluate')
    ev.add_argument('--run', type=Path, required=True)
    ev.add_argument('--audio-outputs', type=Path, help='oracle_gender.py outputs.json (SX-L1)')
    ev.add_argument(
        '--same-space',
        action='append',
        help='system speaker key_id vouched to be in the head space',
    )
    ev.add_argument('--operating-set', default='b3')
    ev.add_argument('--v070-speaker-json', type=Path)
    ev.add_argument('--v070-media-map', default='1=karpathy_full,2=ES2004a,3=IS1009a')
    ev.add_argument('--aggregate-dir', type=Path)
    ev.add_argument('--date', default='undated')
    ev.set_defaults(func=cmd_evaluate)
    ex = sub.add_parser('export')
    ex.add_argument('--run', type=Path, required=True)
    ex.add_argument('--assets-dir', type=Path, required=True)
    ex.add_argument('--abstain-below-s', type=float, default=0.0)
    ex.set_defaults(func=cmd_export)
    return ap


def main(argv: list[str] | None = None) -> int:
    """Run the chosen subcommand and map pending-leg and bank errors to exit codes."""
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except pipeline.PendingLegError as exc:
        print(f'gender_head: pending leg: {exc}', file=sys.stderr)
        return EXIT_PENDING
    except BankError as exc:
        print(f'gender_head: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
