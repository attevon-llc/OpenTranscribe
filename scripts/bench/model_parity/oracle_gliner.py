#!/usr/bin/env python3
r"""GLiNER-PII oracle: Presidio's ``GLiNERRecognizer`` with the app's configuration, CPU in FP32.

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 python -I scripts/bench/model_parity/oracle_gliner.py \
        [--sets pii300,e21_5] [--limit N]

v0.7.0's ``build_analyzer(use_gliner=True)`` (``scripts/bench/pii_oracle/v070_analyzer.py``): ``knowledgator/gliner-pii-base-v1.0`` through
``GLiNERRecognizer`` with the label mapping, ``flat_ner=False``, ``multi_label=True`` and the CPU
device the app resolves without a GPU. All results of the analyzer are recorded as ``[entity, start,
end, score, recognizer]`` per 2,000-character chunk; the comparison keeps the rows whose recognizer
is ``GLiNERRecognizer``. Output ``outputs.json``: ``sets: {set: [{id, results}]}``.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pii_oracle'))
import oracle_common as oc
import oracle_pii_units as units
import v070_analyzer


def main() -> int:
    """Compute the GLiNER entity oracle outputs for the chosen sets and return the exit status."""
    parser = oc.base_parser(__doc__ or '')
    parser.add_argument('--sets', default=','.join(units.GLINER_SETS))
    args = parser.parse_args()
    wanted = [s for s in args.sets.split(',') if s]
    loaded = {name: units.set_units(name) for name in wanted}
    paths = sorted({p for ps, _ in loaded.values() for p in ps})

    def compute() -> oc.OracleResult:
        oc.bootstrap_app()
        oc.set_threads(args.threads)
        analyzer = v070_analyzer.build_analyzer(use_gliner=True)
        names = sorted(r.name for r in analyzer.registry.recognizers)
        if 'GLiNERRecognizer' not in names:
            raise SystemExit('the GLiNER recognizer did not load; the oracle would be spaCy only')
        started = time.perf_counter()
        out: dict[str, list] = {}
        for name in wanted:
            chunks = oc.limited(oc.chunked(loaded[name][1], v070_analyzer.MAX_CHARS), args.limit)
            out[name] = [
                {
                    'id': c['id'],
                    'results': [
                        units.result_row(r) for r in analyzer.analyze(text=c['text'], language='en')
                    ],
                }
                for c in chunks
            ]
        timing = {'seconds_inference': round(time.perf_counter() - started, 3)}
        return {'sets': out, 'analyzer': names}, None, {'timings': timing}

    oc.run_cached(
        oracle='gliner', model_id='gliner-pii', inputs=paths, script=__file__, args=args,
        compute=compute,
    )  # fmt: skip # hand-wrapped call kept readable
    return 0


if __name__ == '__main__':
    sys.exit(main())
