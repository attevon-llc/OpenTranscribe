#!/usr/bin/env python3
r"""Search-embedding oracle: sentence-transformers on the CPU in FP32 at the 128-token window.

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 python -I scripts/bench/model_parity/oracle_embed.py \
        --model embed-minilm-l6 [--limit N]

Each catalog model (``core/embedding_models.py``) is loaded with its own ``modules.json`` (pooling,
dense head, normalisation) and ``max_seq_length = 128``, the window OpenSearch ML Commons embeds
(``embeddings/truncation.py``: 128 tokens, special tokens included). Inputs (EQ-100): the 64
committed probe texts, every B3 / E21-5 chunk and 100 in-house queries. Output
``tensors.safetensors`` holds ``probe``, ``chunks`` and ``queries`` as float32 ``[n, dim]``;
``outputs.json`` the ids and shapes.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oracle_common as oc

MODELS = [
    'embed-minilm-l6', 'embed-minilm-l12', 'embed-multiqa-minilm', 'embed-paraphrase-multi',
    'embed-mpnet', 'embed-distilroberta', 'embed-distiluse',
]  # fmt: skip # hand-aligned literal layout
WINDOW_TOKENS = 128


def main() -> int:
    """Compute the embedding oracle outputs for the chosen model and return the exit status."""
    parser = oc.base_parser(__doc__ or '')
    parser.add_argument('--model', required=True, choices=MODELS)
    args = parser.parse_args()
    paths = oc.read_inputs('embed_inputs.json')
    data = oc.load_json(paths[0])

    def compute() -> oc.OracleResult:
        from sentence_transformers import SentenceTransformer

        oc.set_threads(args.threads)
        model = SentenceTransformer(str(oc.snapshot(args.model)), device='cpu')
        model.max_seq_length = WINDOW_TOKENS
        started = time.perf_counter()
        parts = {
            'probe': oc.limited(data['probe'], args.limit),
            'chunks': oc.limited([c['text'] for c in data['chunks']], args.limit),
            'queries': oc.limited(data['queries'], args.limit),
        }
        tensors = {
            name: model.encode(texts, batch_size=32, convert_to_numpy=True).astype('float32')
            for name, texts in parts.items()
        }
        outputs = {
            'dimension': model.get_sentence_embedding_dimension(),
            'chunk_ids': oc.limited([c['id'] for c in data['chunks']], args.limit),
            'shapes': {k: list(v.shape) for k, v in tensors.items()},
            'modules': [type(m).__name__ for m in model],
        }
        timing = {'seconds_inference': round(time.perf_counter() - started, 3)}
        return outputs, tensors, {'timings': timing, 'max_seq_length': WINDOW_TOKENS}

    oc.run_cached(
        oracle='embed', model_id=args.model, inputs=paths, script=__file__, args=args,
        compute=compute,
    )  # fmt: skip # hand-wrapped call kept readable
    return 0


if __name__ == '__main__':
    sys.exit(main())
