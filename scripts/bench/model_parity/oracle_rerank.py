#!/usr/bin/env python3
r"""Reranker oracle: sentence-transformers ``CrossEncoder.predict`` on the CPU in FP32.

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 python -I scripts/bench/model_parity/oracle_rerank.py \
        --model rerank-en|rerank-multi [--limit N]

Production policy (``chat/reranker.py``): ``CrossEncoder(name, device="cpu", max_length=512)`` and
``predict([(query, passage), ...])``. Inputs: RQ-50, 50 queries with 40 candidates each. Output
``outputs.json``: ``pools: [{query, ids, scores (production activation), logits (identity)}]``.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oracle_common as oc


def main() -> int:
    """Compute the reranker oracle scores for the chosen model and return the exit status."""
    parser = oc.base_parser(__doc__ or '')
    parser.add_argument('--model', required=True, choices=['rerank-en', 'rerank-multi'])
    args = parser.parse_args()
    paths = oc.read_inputs('rerank_pools.json')
    pools = oc.limited(oc.load_json(paths[0])['pools'], args.limit)

    def compute() -> oc.OracleResult:
        import torch
        from sentence_transformers import CrossEncoder

        oc.set_threads(args.threads)
        model = CrossEncoder(str(oc.snapshot(args.model)), device='cpu', max_length=512)
        started = time.perf_counter()
        out = []
        for pool in pools:
            pairs = [(pool['query'], p['text']) for p in pool['passages']]
            # One forward pass: raw logits, then the activation predict() would apply (the
            # model's own ``activation_fn``: sigmoid for a single-label head).
            logits = model.predict(pairs, activation_fn=torch.nn.Identity())
            scores = model.activation_fn(torch.as_tensor(logits))
            out.append(
                {
                    'query': pool['query'],
                    'ids': [p['id'] for p in pool['passages']],
                    'scores': [float(x) for x in scores.tolist()],
                    'logits': [float(x) for x in logits],
                }
            )
        timing = {'seconds_inference': round(time.perf_counter() - started, 3), 'pools': len(pools)}
        return {'pools': out}, None, {'timings': timing}

    oc.run_cached(
        oracle='rerank', model_id=args.model, inputs=paths, script=__file__, args=args,
        compute=compute,
    )  # fmt: skip # hand-wrapped call kept readable
    return 0


if __name__ == '__main__':
    sys.exit(main())
