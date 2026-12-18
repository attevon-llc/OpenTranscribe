#!/usr/bin/env python3
r"""Simulate a meeting vendor's speaker timeline from reference turns, labels only (SX-4, step 0).

    backend/venv/bin/python scripts/bench/vendor_sim/timeline.py build --ref benchmark/parity_refs/ami/ES2004a.json \
        --recipe room:FEE013+MEE014 --recipe shift:+0.5 --seed 1 --out benchmark/results/v080/sx4/DATE/timelines/
    backend/venv/bin/python scripts/bench/vendor_sim/timeline.py items --timeline DIR/room_FEE013+MEE014/ES2004a.timeline.json
    backend/venv/bin/python scripts/bench/vendor_sim/timeline.py cues --ref benchmark/parity_refs/ami/ES2004a.json --out DIR/cues/

``build`` writes ``<out>/<recipe slug>/<recording>.timeline.json`` (``ot-vendor-timeline/v1``) from
the reference RTTM the ``ot-parity-ref/v1`` file points at; ``--recipe room:all`` is every pair of
participants. ``items`` plans the ``Embed`` items beside a timeline (``ot-vendor-items/v1``).
``cues`` collapses the reference words into a cue-level transcript (``ot-vendor-cues/v1``). No audio
is generated and nothing here reads a model. Reruns give byte-identical files.
Exit codes: 0 done, 2 bad input.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ''):  # run as a script: put ``scripts/`` on the path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from parity.build_word_refs import DATASETS
from parity.diar_metrics import resolve_rttm
from parity.schema import SchemaError, load_reference
from speaker_bank.labels import parse_rttm, participant
from speaker_bank.store import sha256_bytes

from vendor_sim import cues, items, recipes
from vendor_sim.model import Participant, Timeline, dumps, load_timeline, timeline_doc
from vendor_sim.spans import merge, rnd

EXIT_INPUT = 2


def base_timeline(ref_path: Path, rttm_root: Path) -> Timeline:
    """The ``clean`` timeline of one reference: one participant per RTTM speaker."""
    ref = load_reference(ref_path)
    rttm = resolve_rttm(ref.turns_rttm, [rttm_root])
    text = rttm.read_text(encoding='utf-8')
    by_speaker: dict[str, list[tuple[float, float]]] = {}
    for turn in parse_rttm(text):
        by_speaker.setdefault(turn.speaker, []).append((turn.start, turn.end))
    people = []
    for label, turns in sorted(by_speaker.items()):
        who, _ = participant(ref.corpus, ref.recording_id, label)
        people.append(Participant(who, (who,), tuple((rnd(a), rnd(b)) for a, b in merge(turns))))
    return Timeline(
        recording_id=ref.recording_id,
        dataset=ref.corpus,
        duration_s=ref.scored_region[1],
        recipe='clean',
        seed=0,
        reference_rttm_sha256=sha256_bytes(text.encode()),
        participants=tuple(people),
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    print(f'wrote {path}')


def _cmd_build(args: argparse.Namespace) -> int:
    for ref in args.ref:
        base = base_timeline(ref, args.rttm_root)
        specs = [s for spec in args.recipe or ['clean'] for s in (
            recipes.room_recipes(base) if spec == 'room:all' else [spec]
        )]  # fmt: skip # hand-aligned literal layout
        for spec in specs:
            out = recipes.apply_recipe(base, spec, args.seed)
            _write(
                args.out / recipes.slug(spec) / f'{out.recording_id}.timeline.json',
                dumps(timeline_doc(out)),
            )
    return 0


def _cmd_items(args: argparse.Namespace) -> int:
    for path in args.timeline:
        plan = items.plan_items(
            load_timeline(path), probes=args.probes, min_speech_s=args.min_speech_s
        )
        _write(
            (args.out or path.parent) / f'{plan["recording_id"]}.items.json',
            dumps(plan),
        )
    return 0


def _cmd_cues(args: argparse.Namespace) -> int:
    for path in args.ref:
        ref = load_reference(path)
        words = [
            {'w': w.w, 'start': w.start, 'end': w.end, 'speaker': w.speaker} for w in ref.words
        ]
        doc = cues.words_to_cues(
            words, dataset=ref.corpus, recording_id=ref.recording_id,
            max_gap_s=args.max_gap_s, max_len_s=args.max_len_s,
        )  # fmt: skip # hand-wrapped call kept readable
        _write(args.out / f'{ref.recording_id}.cues.json', dumps(doc))
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the command line parser with its build, items and cues subcommands."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    build = sub.add_parser(
        'build', help='reference RTTM to ot-vendor-timeline/v1, one file per recipe'
    )
    build.add_argument('--ref', type=Path, nargs='+', required=True, help='ot-parity-ref/v1 files')
    build.add_argument(
        '--recipe', action='append', help='see recipes.py; repeatable; default clean'
    )
    build.add_argument('--seed', type=int, default=1)
    build.add_argument('--rttm-root', type=Path, default=DATASETS)
    build.add_argument('--out', type=Path, required=True)
    build.set_defaults(func=_cmd_build)
    plan = sub.add_parser('items', help='plan the Embed voiceprint and probe items of a timeline')
    plan.add_argument('--timeline', type=Path, nargs='+', required=True)
    plan.add_argument('--probes', type=int, default=items.PROBES)
    plan.add_argument('--min-speech-s', type=float, default=items.MIN_SPEECH_S)
    plan.add_argument('--out', type=Path, help='default: beside each timeline')
    plan.set_defaults(func=_cmd_items)
    cue = sub.add_parser('cues', help='reference words to a cue-level transcript')
    cue.add_argument('--ref', type=Path, nargs='+', required=True)
    cue.add_argument('--max-gap-s', type=float, default=1.0)
    cue.add_argument('--max-len-s', type=float, default=15.0)
    cue.add_argument('--out', type=Path, required=True)
    cue.set_defaults(func=_cmd_cues)
    return ap


def main(argv: list[str] | None = None) -> int:
    """Run the command line, mapping input errors to their exit code."""
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (SchemaError, ValueError, FileNotFoundError) as exc:
        print(f'vendor_sim: {exc}', file=sys.stderr)
        return EXIT_INPUT


if __name__ == '__main__':
    sys.exit(main())
