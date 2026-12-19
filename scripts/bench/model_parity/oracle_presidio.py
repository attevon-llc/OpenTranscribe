#!/usr/bin/env python3
r"""Presidio oracle: the app's ``AnalyzerEngine`` (spaCy ``en_core_web_sm`` + recognizers), CPU.

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 python -I scripts/bench/model_parity/oracle_presidio.py \
        [--sets pii300,e21,b3,nemo500] [--nlp-sets pii300,b3] [--limit N]

Builds v0.7.0's production analyzer with ``v070_analyzer.build_analyzer(use_gliner=False)``
(``scripts/bench/pii_oracle/v070_analyzer.py``, the app's extra SSN recognizer included) and records, per 2,000-character chunk and before
``_spans_from_raw``, the raw results ``[entity, start, end, score, recognizer]`` of

- ``full``: the whole analyzer (spaCy NER and the pattern recognizers), and
- ``patterns``: a second analyzer with ``SpacyRecognizer`` removed from its registry, the oracle for
  the Rust pattern engine (plan LR-E); it shares the first analyzer's NLP artifacts through
  ``analyze(nlp_artifacts=...)`` so spaCy runs once per chunk.

For the sets named in ``--nlp-sets`` it also writes ``nlp.json``: per chunk the tokens, their
character indices, lemmas, stop/punctuation flags and ``doc.ents``, the fields Presidio reads
(``spacy_nlp_engine.py``). Offsets are code points of the chunk. Output ``outputs.json``:
``sets: {set: [{id, full, patterns}]}`` plus ``analyzer`` (the recognizer names).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pii_oracle'))
import oracle_common as oc
import oracle_pii_units as units
import v070_analyzer


def nlp_row(artifacts: Any) -> dict:
    """Return the tokens, offsets, lemmas and stop/punctuation flags of a Presidio NLP artifact."""
    doc = artifacts.tokens
    return {
        'tokens': [t.text for t in doc],
        'idx': [t.idx for t in doc],
        'lemmas': list(artifacts.lemmas),
        'is_stop': [bool(t.is_stop) for t in doc],
        'is_punct': [bool(t.is_punct) for t in doc],
        'ents': [[e.label_, e.start_char, e.end_char] for e in doc.ents],
    }


def main() -> int:
    """Compute the Presidio oracle outputs for the chosen sets and return the exit status."""
    parser = oc.base_parser(__doc__ or '')
    parser.add_argument('--sets', default=','.join(units.ALL_SETS))
    parser.add_argument('--nlp-sets', default='pii300,b3')
    args = parser.parse_args()
    wanted = [s for s in args.sets.split(',') if s]
    nlp_wanted = set(args.nlp_sets.split(','))
    loaded = {name: units.set_units(name) for name in wanted}
    paths = sorted({p for ps, _ in loaded.values() for p in ps})

    def compute() -> oc.OracleResult:
        oc.bootstrap_app()
        oc.set_threads(args.threads)
        full = v070_analyzer.build_analyzer(use_gliner=False)
        patterns = v070_analyzer.build_analyzer(use_gliner=False)
        patterns.registry.remove_recognizer('SpacyRecognizer')
        started = time.perf_counter()
        out: dict[str, list] = {}
        nlp: dict[str, list] = {}
        for name in wanted:
            rows = []
            nlp_rows = []
            chunks = oc.limited(oc.chunked(loaded[name][1], v070_analyzer.MAX_CHARS), args.limit)
            for chunk in chunks:
                artifacts = full.nlp_engine.process_text(chunk['text'], 'en')
                full_results = full.analyze(
                    text=chunk['text'], language='en', nlp_artifacts=artifacts
                )
                pattern_results = patterns.analyze(
                    text=chunk['text'], language='en', nlp_artifacts=artifacts
                )
                rows.append(
                    {
                        'id': chunk['id'],
                        'full': [units.result_row(r) for r in full_results],
                        'patterns': [units.result_row(r) for r in pattern_results],
                    }
                )
                if name in nlp_wanted:
                    nlp_rows.append({'id': chunk['id'], **nlp_row(artifacts)})
            out[name] = rows
            if nlp_rows:
                nlp[name] = nlp_rows
        timing = {'seconds_inference': round(time.perf_counter() - started, 3)}
        outputs = {
            'sets': out,
            'analyzer': sorted(r.name for r in full.registry.recognizers),
            'patterns_analyzer': sorted(r.name for r in patterns.registry.recognizers),
            'nlp': nlp,
        }
        return outputs, None, {'timings': timing, 'chunks': {k: len(v) for k, v in out.items()}}

    oc.run_cached(
        oracle='presidio', model_id='spacy-en-core-web-sm', inputs=paths, script=__file__,
        args=args, compute=compute,
    )  # fmt: skip # hand-wrapped call kept readable
    return 0


if __name__ == '__main__':
    sys.exit(main())
