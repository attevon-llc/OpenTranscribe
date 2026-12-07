#!/usr/bin/env python3
r"""Stitch real labelled speech (AMI / ICSI) into conversations with a known speaker pattern.

Run from the ``scripts`` directory (the package is ``speaker_stitch``)::

    python -m speaker_stitch.stitch build --speakers 25 --pattern random_turns --seed 7 \\
        --source ami:test --source icsi --out .claude/tmp/speaker-stitch
    python -m speaker_stitch.stitch render speaker_stitch/manifests/*.json --check
    python -m speaker_stitch.stitch build-set --out .claude/tmp/speaker-stitch --manifests-dir X

Outputs per conversation ``<name>``: ``<name>.wav`` (16 kHz mono), ``<name>.rttm`` (exact
reference, one line per clip) and ``<name>.manifest.json`` (seed, pattern, every clip's source
file, sha256, sample interval and offset; rendering needs nothing else, so any file is
reproducible from its manifest). Nothing is written under the corpus root; audio is never
committed (the default output directory ``.claude/tmp/speaker-stitch`` is git-ignored).

Clips are word-bounded runs of one speaker, kept at least a guard margin from every other
speaker's annotated speech; each is cut at a quiet moment 0.1-0.3 s outside its first and last
word (never inside a word; a clip without that room is dropped, not shortened). Turn offsets
(gaps and small overlaps) and turn lengths are drawn from distributions measured on real
meetings (``measure.py``, ``measured/conversation_stats.json``), clips are loudness-matched
with FFmpeg ``ebur128`` (needs ``--ffmpeg-dir``/``OT_FFMPEG_DIR``: the pinned build extracted
from the image; only building needs it, rendering does not) and a room-tone bed made of real
non-speech audio runs under the whole file. The default source is the AMI ``test`` split;
asking for more speakers than it has (16) needs an explicit wider ``--source``.

Patterns: round_robin, random_turns (seeded), return_after_gap (a speaker is silent at least
``--return-gap-s`` then returns), interjections (turns of at most ``--interjection-max-s``
between longer turns), long_monologue. ``--overlap-s Y --overlap-every K`` mixes every K-th
turn onto the end of the previous speaker for Y seconds; the RTTM then carries that overlap.
Every clip is RMS-normalised and edge-faded before mixing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .clips import DEFAULT_ROOT, Catalogue, Source, load_catalogue
from .compose import PATTERNS, ComposeParams, ConversationModel
from .loudness import LoudnessFn, ffmpeg_loudness
from .measure import STATS_PATH, load_stats
from .plan import BuildRules, plan_manifest
from .render import render

DEFAULT_OUT = Path('.claude/tmp/speaker-stitch')
STANDARD_SOURCES = ['ami:test', 'icsi']
# (name, speakers, pattern, seed, extra ComposeParams fields)
STANDARD_SET: list[tuple[str, int, str, int, dict[str, Any]]] = [
    *(
        (f'{pat}_{n:02d}', n, pat, 800 + n, {})
        for n in (5, 10, 25, 40)
        for pat in ('random_turns', 'return_after_gap')
    ),
    ('interjections_10', 10, 'interjections', 810, {}),
    ('long_monologue_10', 10, 'long_monologue', 811, {}),
    ('random_turns_10_overlap', 10, 'random_turns', 812, {'overlap_s': 1.0, 'overlap_every': 3}),
]


def _build_one(
    name: str,
    params: ComposeParams,
    args: argparse.Namespace,
    cat: Catalogue,
    model: ConversationModel,
    loudness: LoudnessFn,
    manifests_dir: Path,
) -> Path:
    rules = BuildRules(
        args.root,
        tuple(args.source),
        args.guard_s,
        args.min_clip_s,
        args.max_clip_s,
        args.min_roll_s,
        args.max_roll_s,
        args.target_lufs,
    )
    manifest = plan_manifest(name, params, cat, model, loudness, rules)
    args.out.mkdir(parents=True, exist_ok=True)
    manifest.update(render(manifest, args.root, args.out))
    manifests_dir.mkdir(parents=True, exist_ok=True)
    path = manifests_dir / f'{name}.manifest.json'
    path.write_text(json.dumps(manifest, indent=1, sort_keys=True) + '\n')
    return path


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument('--root', type=Path, default=DEFAULT_ROOT, help='corpus root (read only)')
    p.add_argument('--out', type=Path, default=DEFAULT_OUT, help='where WAV/RTTM/manifest go')
    p.add_argument('--source', action='append', help='dataset[:split], repeatable')
    p.add_argument('--guard-s', type=float, default=0.5, help='margin clear of other speakers')
    p.add_argument('--min-clip-s', type=float, default=0.4)
    p.add_argument('--max-clip-s', type=float, default=30.0)
    p.add_argument('--min-roll-s', type=float, default=0.1, help='shortest pre/post-roll')
    p.add_argument('--max-roll-s', type=float, default=0.3, help='longest pre/post-roll')
    p.add_argument('--target-lufs', type=float, default=-23.0, help='integrated loudness per clip')
    p.add_argument(
        '--ffmpeg-dir',
        type=Path,
        default=os.environ.get('OT_FFMPEG_DIR'),
        help='pinned FFmpeg tree with bin/ and lib/ (env OT_FFMPEG_DIR)',
    )
    p.add_argument('--stats', type=Path, default=STATS_PATH, help='measured conversation stats')


def _params(args: argparse.Namespace) -> ComposeParams:
    return ComposeParams(
        pattern=args.pattern,
        n_speakers=args.speakers,
        seed=args.seed,
        turns_per_speaker=args.turns_per_speaker,
        turn_min_s=args.turn_min_s,
        turn_max_s=args.turn_max_s,
        min_clips=args.min_clips,
        return_gap_s=args.return_gap_s,
        interjection_max_s=args.interjection_max_s,
        monologue_s=args.monologue_s,
        overlap_s=args.overlap_s,
        overlap_every=args.overlap_every,
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build', help='compose, render and write one conversation')
    _add_common(b)
    b.add_argument('--speakers', type=int, required=True, help='distinct speakers (>= 2, no cap)')
    b.add_argument('--pattern', choices=PATTERNS, required=True)
    b.add_argument('--seed', type=int, default=0)
    b.add_argument('--name', help='default <pattern>_<speakers>_s<seed>')
    b.add_argument('--turns-per-speaker', type=int, default=2)
    b.add_argument('--turn-min-s', type=float, default=0.5)
    b.add_argument('--turn-max-s', type=float, default=15.0)
    b.add_argument('--min-clips', type=int, default=4, help='clips a speaker needs to qualify')
    b.add_argument('--return-gap-s', type=float, default=60.0)
    b.add_argument('--interjection-max-s', type=float, default=1.0)
    b.add_argument('--monologue-s', type=float, default=120.0)
    b.add_argument('--overlap-s', type=float, default=0.0)
    b.add_argument('--overlap-every', type=int, default=0)
    b.add_argument('--manifests-dir', type=Path, help='manifest destination (default --out)')
    s = sub.add_parser('build-set', help='build the standard committed manifest set')
    _add_common(s)
    s.add_argument('--manifests-dir', type=Path, required=True)
    r = sub.add_parser('render', help='re-render manifests; --check compares the audio sha256')
    r.add_argument('manifests', nargs='+', type=Path)
    r.add_argument('--root', type=Path, default=DEFAULT_ROOT)
    r.add_argument('--out', type=Path, default=DEFAULT_OUT)
    r.add_argument('--check', action='store_true')
    r.add_argument('--hash-sources', action='store_true', help='hash source audio files')
    args = ap.parse_args(argv)

    if args.cmd == 'render':
        bad = 0
        for path in args.manifests:
            manifest = json.loads(path.read_text())
            got = render(manifest, args.root, args.out, args.hash_sources)
            ok = got == {k: manifest.get(k) for k in got}
            bad += args.check and not ok
            print(f'{manifest["name"]}: {"OK" if ok else "MISMATCH"} {got["audio_sha256"][:16]}')
        return 1 if bad else 0

    args.source = args.source or ['ami:test']
    if args.cmd == 'build-set':
        args.source = STANDARD_SOURCES
    if args.ffmpeg_dir is None:
        print(
            'error: --ffmpeg-dir or OT_FFMPEG_DIR (pinned FFmpeg tree) is required', file=sys.stderr
        )
        return 2
    try:
        cat = load_catalogue(
            args.root,
            [Source.parse(s) for s in args.source],
            guard_s=args.guard_s,
            min_len_s=args.min_clip_s,
            max_len_s=args.max_clip_s,
            min_roll_s=args.min_roll_s,
            max_roll_s=args.max_roll_s,
        )
        model = ConversationModel.from_stats(load_stats(args.stats))
        loudness = ffmpeg_loudness(args.ffmpeg_dir)
        if args.cmd == 'build':
            name = args.name or f'{args.pattern}_{args.speakers:02d}_s{args.seed}'
            print(
                _build_one(
                    name, _params(args), args, cat, model, loudness, args.manifests_dir or args.out
                )
            )
        else:
            for name, n, pattern, seed, extra in STANDARD_SET:
                params = ComposeParams(pattern=pattern, n_speakers=n, seed=seed, **extra)
                print(_build_one(name, params, args, cat, model, loudness, args.manifests_dir))
    except ValueError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
