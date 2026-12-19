#!/usr/bin/env python3
r"""Toxicity oracle: the app's ``transformers`` text-classification pipeline on the CPU in FP32.

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 python -I scripts/bench/model_parity/oracle_toxicity.py \
        --model toxicity-en [--limit N] [--threads N]

v0.7.0's production policy (the engine serves it now): ``pipeline("text-classification",
top_k=None, device=-1, truncation=True, max_length=512)``, text cut to 2,000 characters first,
batch size 32, scores normalised by the app's ``toxicity._normalize_scores``. Inputs: ``toxicity-en``
scores TOX-1k (civil_comments) and every turn of E21-5 and B3; ``toxicity-multi`` scores TOX-ML
(tier B, outputs stay under the git-ignored work directory). Output ``outputs.json``:
``items: [{id, scores: {label: p}, toxic}]`` in input order.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oracle_common as oc


def inputs_for(model_id: str) -> tuple[list[Path], list[dict[str, str]]]:
    """The input files and the ``{id, text}`` list to score for one toxicity model."""
    if model_id == 'toxicity-en':
        paths = oc.read_inputs('tox1k.json', 'e21_5.json', 'e21/*.json', 'b3/*.json')
        items = [
            {'id': f'tox1k#{i}', 'text': row['text']}
            for i, row in enumerate(oc.load_json(paths[0])['texts'])
        ]
        return paths, items + oc.turn_texts()
    paths = oc.read_inputs('tox_ml.json')
    languages = oc.load_json(paths[0])['languages']
    items = [
        {'id': f'{lang}#{i}', 'text': row['text']}
        for lang, rows in sorted(languages.items())
        for i, row in enumerate(rows)
    ]
    return paths, items


def main() -> int:
    """Compute the toxicity oracle scores for the chosen model and return the exit status."""
    parser = oc.base_parser(__doc__ or '')
    parser.add_argument('--model', required=True, choices=['toxicity-en', 'toxicity-multi'])
    args = parser.parse_args()
    paths, items = inputs_for(args.model)
    items = oc.limited(items, args.limit)

    def compute() -> oc.OracleResult:
        oc.bootstrap_app()
        import torch
        from transformers import pipeline

        from app.services.redaction.detectors import toxicity

        oc.set_threads(args.threads)
        model_path = str(oc.snapshot(args.model))
        pipe = pipeline(
            'text-classification',
            model=model_path,
            top_k=None,
            device=-1,
            truncation=True,
            max_length=512,
        )
        started = time.perf_counter()
        results = []
        cut = [it['text'][: oc.TEXT_CAP] for it in items]
        non_blank = [i for i, t in enumerate(cut) if t.strip()]
        with torch.inference_mode():
            raw_all = (
                cast(list[list[dict[str, Any]]], pipe([cut[i] for i in non_blank], batch_size=32))
                if non_blank
                else []
            )
        by_index = dict(zip(non_blank, raw_all, strict=True))
        for i, item in enumerate(items):
            if i not in by_index:
                results.append({'id': item['id'], 'scores': None, 'toxic': None})
                continue
            raw = {entry['label']: entry['score'] for entry in by_index[i]}
            scores = toxicity._normalize_scores(raw, model_path)
            scores.pop('model', None)
            toxic = scores.pop('toxic')
            results.append({'id': item['id'], 'scores': scores, 'toxic': toxic})
        timing = {'seconds_inference': round(time.perf_counter() - started, 3), 'items': len(items)}
        return {'items': results}, None, {'timings': timing}

    oc.run_cached(
        oracle='toxicity', model_id=args.model, inputs=paths, script=__file__, args=args,
        compute=compute,
    )  # fmt: skip # hand-wrapped call kept readable
    return 0


if __name__ == '__main__':
    sys.exit(main())
