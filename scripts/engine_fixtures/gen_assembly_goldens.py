#!/usr/bin/env python3
"""Write the goldens of the engine's assembly port (``ot-engine-assemble``), from the Python oracle.

The Rust port must equal the Python pipeline that finalises a
transcript today. This script runs the **real Python functions** on each input case of
``assembly_cases.py`` (and on the two frozen Karpathy fixtures) and records what they return, stage
by stage, so each Rust module is tested against its own stage and the whole chain against the end:

====================  =========================================================================
``split``             ``split_sentences_nltk(raw)`` (NLTK punkt, English)
``dedup_clamp``       ``clean_segments(raw, enable_sentence_splitting=False)``
``clean``             ``clean_segments(raw)``: split, dedup, clamp
``assigned``          ``assign_speakers(turns, clean, granularity)``; no turns: ``SPEAKER_00``
``finalized_off``     ``finalize_segments(assigned)`` with boundary smoothing off
``finalized_on``      ``finalize_segments(assigned, smoothing)`` with it on
``sentence_spans``    NLTK ``span_tokenize`` of every raw segment's stripped text (code points)
====================  =========================================================================

Output goes to ``backend/tests/fixtures/engine_assembly/<case>.in.json`` and ``.out.json``. The
inputs of the two Karpathy cases are not copied: they name the frozen ``*.rawinfer.json`` of
``backend/tests/fixtures/boundary/``. ``--check`` regenerates in memory and diffs against the files
on disk (the unit test ``test_engine_assembly_goldens_current.py`` runs it), so the goldens cannot
rot while the Python implementation exists.

The oracle is the backend venv (nltk 3.10.4, numpy 2.4.6) with the NLTK ``punkt_tab`` English
parameters from the model volume; their sha256 are recorded in every output. CPU only, offline::

    backend/venv/bin/python scripts/engine_fixtures/gen_assembly_goldens.py            # write
    backend/venv/bin/python scripts/engine_fixtures/gen_assembly_goldens.py --check    # diff only
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import nltk
import numpy as np
from assembly_cases import KARPATHY_FIXTURES, SMOOTHING_ON, synthetic_cases
from nltk.data import find as nltk_find
from nltk.data import load as nltk_load

REPO = Path(__file__).resolve().parents[2]
DEFAULT_OUT = REPO / 'backend' / 'tests' / 'fixtures' / 'engine_assembly'
COMMAND = 'backend/venv/bin/python scripts/engine_fixtures/gen_assembly_goldens.py'
IN_SCHEMA = 'ot-assembly-golden-in/v1'
OUT_SCHEMA = 'ot-assembly-golden-out/v1'


def bootstrap_backend() -> None:
    """Make ``app`` importable. ``app.core.config`` creates its temp dir at import, so keep it
    out of the filesystem root."""
    sys.path.insert(0, str(REPO / 'backend'))
    os.environ.setdefault('TEMP_DIR', tempfile.mkdtemp(prefix='ot-assembly-goldens-'))


def oracle_meta() -> dict[str, Any]:
    """Versions and parameter hashes of the oracle; refuses to run without the punkt corpus."""
    try:
        params = Path(str(nltk_find('tokenizers/punkt_tab/english')))
    except LookupError as exc:
        raise SystemExit(f'NLTK punkt_tab (english) is not installed: {exc}') from exc
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(params.iterdir())}
    return {'nltk': nltk.__version__, 'numpy': np.__version__, 'punkt_tab_english_sha256': hashes}


def load_input(spec: dict[str, Any]) -> tuple[list[dict], list[dict]]:
    """The raw segments and turns of a case, reading the frozen fixture when it names one."""
    source = spec.get('source')
    if source is None:
        return spec['raw_segments'], spec['turns']
    frozen = json.loads((REPO / source['rawinfer']).read_text())
    return frozen['raw_segments'], frozen['diarize_records']


def frame(turns: list[dict]) -> Any:
    """The frame ``assign_speakers`` reads, built as ``_FinalizeStage`` builds it."""
    from app.transcription.diarize_result import DiarizeResult

    return DiarizeResult(
        start=np.array([t['start'] for t in turns]),
        end=np.array([t['end'] for t in turns]),
        speaker=np.array([t['speaker'] for t in turns]),
    )


def encode_word(w: dict[str, Any]) -> list[Any]:
    """``[word, start, end, probability, speaker, overlap_margin]``; absent keys are null."""
    return [
        w['word'],
        w['start'],
        w['end'],
        w.get('probability'),
        w.get('speaker'),
        None if w.get('_overlap_margin') is None else float(w['_overlap_margin']),
    ]


def encode(segments: list[dict]) -> list[dict[str, Any]]:
    """Segments as the goldens store them (only what the engine's ``AssignedSegment`` carries)."""
    return [
        {
            'text': s['text'],
            'start': float(s['start']),
            'end': float(s['end']),
            'speaker': s.get('speaker'),
            'words': [encode_word(w) for w in s.get('words') or []],
        }
        for s in segments
    ]


def sentence_spans(raw: list[dict]) -> list[list[list[int]] | None]:
    """Punkt spans (code-point offsets) of each raw segment's stripped text; null if blank."""
    splitter = nltk_load('tokenizers/punkt/english.pickle')
    out: list[list[list[int]] | None] = []
    for seg in raw:
        text = seg.get('text', '').strip()
        out.append([list(sp) for sp in splitter.span_tokenize(text)] if text else None)
    return out


def run_case(spec: dict[str, Any]) -> dict[str, Any]:
    """Every stage of one case, by running the Python functions on private copies."""
    from app.transcription.boundary_resolver import BoundarySmoothingConfig
    from app.transcription.segment_dedup import clean_segments, split_sentences_nltk
    from app.transcription.speaker_assigner import assign_speakers
    from app.utils.segment_postprocess import finalize_segments

    raw, turns = load_input(spec)
    granularity = spec['granularity']
    clean = clean_segments(copy.deepcopy(raw))
    if turns:
        assigned = assign_speakers(frame(turns), {'segments': copy.deepcopy(clean)}, granularity)[
            'segments'
        ]
    else:
        assigned = copy.deepcopy(clean)
        for seg in assigned:
            seg['speaker'] = 'SPEAKER_00'
            for w in seg.get('words', []):
                w['speaker'] = 'SPEAKER_00'
    off = finalize_segments(copy.deepcopy(assigned), BoundarySmoothingConfig(enabled=False))
    on = finalize_segments(copy.deepcopy(assigned), BoundarySmoothingConfig(**spec['smoothing_on']))
    spans = sentence_spans(raw)
    stages = {
        'split': encode(split_sentences_nltk(copy.deepcopy(raw))),
        'dedup_clamp': encode(clean_segments(copy.deepcopy(raw), enable_sentence_splitting=False)),
        'clean': encode(clean),
        'assigned': encode(assigned),
        'finalized_off': encode(off),
        'finalized_on': encode(on),
    }
    for omitted in spec.get('omit_stages', []):
        del stages[omitted]
    return {
        'stages': stages,
        'sentence_spans': spans,
        'split_stats': {
            'segments': len(spans),
            'multi_sentence': sum(1 for s in spans if s is not None and len(s) > 1),
        },
    }


def case_files() -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """``{case: (in.json content, out.json content)}`` for every case."""
    meta = oracle_meta()
    cases: dict[str, dict[str, Any]] = synthetic_cases()
    for name, rel in KARPATHY_FIXTURES.items():
        cases[name] = {
            'note': 'the frozen 10-minute Karpathy raw inference (issue #193 fixture)',
            'granularity': 'word',
            'smoothing_on': SMOOTHING_ON,
            'source': {'rawinfer': rel},
            # Unsplit, it is the raw input almost word for word: no new evidence for 170 KB.
            'omit_stages': ['dedup_clamp'],
        }
    files = {}
    for name, spec in sorted(cases.items()):
        body = {'schema': IN_SCHEMA, 'case': name, **spec}
        out = {'schema': OUT_SCHEMA, 'case': name, 'generator': COMMAND, 'oracle': meta}
        out.update(run_case(spec))
        files[name] = (body, out)
    return files


def render(doc: dict[str, Any], indent: int | None) -> str:
    """The file text: inputs indented for review, outputs compact (they are large)."""
    if indent is None:
        return json.dumps(doc, separators=(',', ':'), ensure_ascii=False) + '\n'
    return json.dumps(doc, indent=indent, ensure_ascii=False) + '\n'


def main() -> int:
    """Write the goldens, or with ``--check`` report every file that differs."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--out', type=Path, default=DEFAULT_OUT, help='fixture directory')
    parser.add_argument('--check', action='store_true', help='diff against disk, write nothing')
    args = parser.parse_args()

    bootstrap_backend()
    files = case_files()
    expected: dict[Path, str] = {}
    for name, (body, out) in files.items():
        expected[args.out / f'{name}.in.json'] = render(body, 1)
        expected[args.out / f'{name}.out.json'] = render(out, None)

    if args.check:
        stale = [p for p, text in expected.items() if not p.exists() or p.read_text() != text]
        stale += [p for p in sorted(args.out.glob('*.json')) if p not in expected]
        for path in stale:
            print(f'stale: {path}', file=sys.stderr)
        if stale:
            print(f'regenerate with: {COMMAND}', file=sys.stderr)
        return 1 if stale else 0

    args.out.mkdir(parents=True, exist_ok=True)
    for path in sorted(args.out.glob('*.json')):
        if path not in expected:
            path.unlink()
    for path, text in expected.items():
        path.write_text(text)
    for name, (_, out) in files.items():
        stats = out['split_stats']
        print(f'{name}: {stats["multi_sentence"]}/{stats["segments"]} segments split')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
