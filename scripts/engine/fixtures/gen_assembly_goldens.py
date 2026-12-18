#!/usr/bin/env python3
"""Write the goldens of the engine's assembly port (``ot-engine-assemble``), from the Python oracle.

The Rust port must equal the Python pipeline that finalises a
transcript today. This script runs the **real Python functions** on each input case of
``assembly_cases.py`` (and on the two frozen Karpathy fixtures) and records what they return, stage
by stage, so each Rust module is tested against its own stage and the whole chain against the end:

====================  =========================================================================
``split``             ``split_sentences(raw)`` over the recorded sentence spans
``dedup_clamp``       ``clean_segments(raw, enable_sentence_splitting=False)``
``clean``             ``clean_segments(raw)``: split, dedup, clamp
``assigned``          ``assign_speakers(turns, clean, granularity)``; no turns: ``SPEAKER_00``
``finalized_off``     ``finalize_segments(assigned)`` with boundary smoothing off
``finalized_on``      ``finalize_segments(assigned, smoothing)`` with it on
``sentence_spans``    NLTK ``span_tokenize`` of every raw segment's stripped text (code points),
                      recorded once and carried forward (below)
====================  =========================================================================

Output goes to ``backend/tests/fixtures/engine_assembly/<case>.in.json`` and ``.out.json``. The
inputs of the two Karpathy cases are not copied: they name the frozen ``*.rawinfer.json`` of
``backend/tests/fixtures/boundary/``. ``--check`` regenerates in memory and diffs against the files
on disk (the unit test ``test_engine_assembly_goldens_current.py`` runs it), so the goldens cannot
rot while the Python implementation exists.

The ``sentence_spans`` stage is recorded data, not recomputed. The spans were written by NLTK 3.10.4
with the ``punkt_tab`` English parameters whose sha256 every output's ``oracle`` records; since the
backend splits sentences through the engine's ``Text.Sentences`` (42da9437d) and no longer has the
nltk package (e6d8e9a0a), there is no Python Punkt left to re-run. The engine's Punkt port is held
to these spans by ``sentence_split_points_equal_nltk`` in ``ot-engine-assemble``. Every other stage
is re-derived from the live Python functions, with ``Text.Sentences`` answered from the recorded
spans, so ``split`` and ``clean`` still check the Python word and time mapping. A new case has no
recorded spans and is refused. CPU only, offline::

    backend/venv/bin/python scripts/engine/fixtures/gen_assembly_goldens.py            # write
    backend/venv/bin/python scripts/engine/fixtures/gen_assembly_goldens.py --check    # diff only
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import os
import sys
import tempfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import numpy as np
from assembly_cases import KARPATHY_FIXTURES, SMOOTHING_ON, synthetic_cases

REPO = Path(__file__).resolve().parents[3]
DEFAULT_OUT = REPO / 'backend' / 'tests' / 'fixtures' / 'engine_assembly'
COMMAND = 'backend/venv/bin/python scripts/engine/fixtures/gen_assembly_goldens.py'
IN_SCHEMA = 'ot-assembly-golden-in/v1'
OUT_SCHEMA = 'ot-assembly-golden-out/v1'


def bootstrap_backend() -> None:
    """Make ``app`` importable.

    ``app.core.config`` creates its temp dir at import, so keep it
    out of the filesystem root.
    """
    sys.path.insert(0, str(REPO / 'backend'))
    os.environ.setdefault('TEMP_DIR', tempfile.mkdtemp(prefix='ot-assembly-goldens-'))


def recorded_output(case: str) -> dict[str, Any]:
    """The committed output of ``case``, which holds its recorded sentence spans."""
    path = DEFAULT_OUT / f'{case}.out.json'
    if not path.exists():
        raise SystemExit(
            f'{case}: no recorded sentence spans ({path} is missing); the NLTK oracle that wrote '
            'them is gone, so a new case needs its spans from an NLTK 3.10.4 punkt_tab run'
        )
    recorded: dict[str, Any] = json.loads(path.read_text())
    return recorded


def oracle_meta(recorded: dict[str, Any]) -> dict[str, Any]:
    """The Punkt provenance the spans were recorded with, and the numpy that ran this pass."""
    punkt = recorded['oracle']
    return {
        'nltk': punkt['nltk'],
        'numpy': np.__version__,
        'punkt_tab_english_sha256': punkt['punkt_tab_english_sha256'],
    }


def load_input(spec: dict[str, Any]) -> tuple[list[dict], list[dict]]:
    """The raw segments and turns of a case, reading the frozen fixture when it names one."""
    source = spec.get('source')
    if source is None:
        return spec['raw_segments'], spec['turns']
    frozen = json.loads((REPO / source['rawinfer']).read_text())
    return frozen['raw_segments'], frozen['diarize_records']


def frame(turns: list[dict]) -> Any:
    """The frame ``assign_speakers`` reads, built as ``_FinalizeStage`` builds it."""
    from app.services.diarization.diarize_result import DiarizeResult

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


def recorded_spans(case: str, raw: list[dict], recorded: dict[str, Any]) -> list[Any]:
    """The recorded Punkt spans of each raw segment's stripped text; null where it is blank."""
    spans: list[Any] = recorded['sentence_spans']
    blank = [not seg.get('text', '').strip() for seg in raw]
    if len(spans) != len(raw) or blank != [s is None for s in spans]:
        raise SystemExit(f'{case}: the recorded sentence spans do not fit its raw segments')
    return spans


@contextlib.contextmanager
def sentences_from(raw: list[dict], spans: list[Any]) -> Iterator[None]:
    """Answer the backend's ``Text.Sentences`` calls with the recorded spans for the run."""
    from app.engine_client import text as engine_text

    by_text = {
        seg.get('text', '').strip(): [(int(a), int(b)) for a, b in sp]
        for seg, sp in zip(raw, spans, strict=True)
        if sp is not None
    }

    def sentences(
        texts: Sequence[str],
        language: str | None,
        *,
        priority: engine_text.Priority,
        timeout_s: float,
    ) -> engine_text.SentencesResult:
        # The recorded splitter answers from the fixture and has no use for the call options.
        del language, priority, timeout_s
        return engine_text.SentencesResult('recorded-nltk-punkt', [by_text[t] for t in texts])

    real = engine_text.sentences
    engine_text.sentences = sentences
    try:
        yield
    finally:
        engine_text.sentences = real


def run_case(name: str, spec: dict[str, Any], recorded: dict[str, Any]) -> dict[str, Any]:
    """Every stage of one case, by running the Python functions on private copies."""
    raw, turns = load_input(spec)
    spans = recorded_spans(name, raw, recorded)
    with sentences_from(raw, spans):
        stages = python_stages(spec, raw, turns)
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


def python_stages(spec: dict[str, Any], raw: list[dict], turns: list[dict]) -> dict[str, Any]:
    """``split`` through ``finalized_on``, from the live Python functions."""
    from app.services.diarization.boundary_resolver import BoundarySmoothingConfig
    from app.services.diarization.segment_dedup import clean_segments, split_sentences
    from app.services.diarization.segment_postprocess import finalize_segments
    from app.services.diarization.speaker_assigner import assign_speakers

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
    return {
        'split': encode(split_sentences(copy.deepcopy(raw))),
        'dedup_clamp': encode(clean_segments(copy.deepcopy(raw), enable_sentence_splitting=False)),
        'clean': encode(clean),
        'assigned': encode(assigned),
        'finalized_off': encode(off),
        'finalized_on': encode(on),
    }


def case_files() -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    """``{case: (in.json content, out.json content)}`` for every case."""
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
        recorded = recorded_output(name)
        out = {
            'schema': OUT_SCHEMA,
            'case': name,
            'generator': COMMAND,
            'oracle': oracle_meta(recorded),
        }
        out.update(run_case(name, spec, recorded))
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
