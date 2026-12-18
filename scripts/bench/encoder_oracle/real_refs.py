#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "numpy==2.4.6",
#   "safetensors==0.8.0",
#   "sentence-transformers==5.7.0",
#   "torch==2.11.0",
#   "transformers==5.10.4",
# ]
# ///
r"""O-real-enc: three real BERT-family models through their production APIs, FP32 CPU (RF-E1).

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 backend/venv/bin/python -I \
        scripts/bench/encoder_oracle/real_refs.py \
        --out <main checkout>/.claude/work/model-parity/encoder-real \
        --manifest engine/crates/ot-encoder/tests/fixtures/real/MANIFEST.sha256

Each model runs the call the backend makes, on three fixed texts of different lengths:

- ``toxic-bert``: ``pipeline("text-classification", top_k=None, truncation=True,
  max_length=512)`` (``backend/app/services/redaction/detectors/toxicity.py``), plus the raw
  logits of the same tokenization;
- ``ms-marco-minilm``: ``CrossEncoder(max_length=512).predict(pairs)``
  (``backend/app/services/chat/reranker.py``), whose activation for this checkpoint is
  ``Identity``, so the score is the logit;
- ``all-minilm-l6``: ``SentenceTransformer.encode`` (mean pooling, Normalize).

Per model it writes ``<out>/<model>/inputs.json`` (the padded ids, token types and lengths the
tokenizer produced, so the Rust side runs the same ids without a tokenizer, and the snapshot
path) and ``<out>/<model>/outputs.safetensors`` (FP32: ``logits`` and ``scores``, or
``embedding``). Outputs stay outside git (plan section 7.0 rule 4); ``--manifest`` writes their
sha256 lines, which is the file committed. The Rust test is
``OT_ENCODER_REAL_DIR=<out> cargo test -p ot-encoder --test reference_real -- --ignored``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'model_parity'))
import parity_common as pc

MODELS = pc.models_dir()
TOXIC = MODELS / (
    'huggingface/hub/models--unitary--toxic-bert/snapshots/4d6c22e74ba2fdd26bc4f7238f50766b045a0d94'
)
# The Hub cache under models/huggingface holds only tokenizer_config.json for the pinned
# revision of the reranker and no safetensors for MiniLM; the sentence-transformers cache holds
# complete snapshots (MiniLM at its current main, c9745ed1).
RERANK = MODELS / (
    'sentence-transformers/models--cross-encoder--ms-marco-MiniLM-L-6-v2/snapshots/'
    '233902d25c440f23af6f7d6e94d2946bac0bee0a'
)
MINILM = MODELS / (
    'sentence-transformers/models--sentence-transformers--all-MiniLM-L6-v2/snapshots/'
    'c9745ed1d9f207416be6d2e6f8de32d1f16199bf'
)

TEXTS = [
    'The quarterly results beat expectations, and the board approved a larger dividend.',
    'You are a complete idiot and nobody wants you here.',
    'Thanks, see you tomorrow.',
]
QUERY = 'When will the dividend be paid?'


def refuse_gpu() -> None:
    """The oracle is CPU only: a visible device means the caller forgot rule 4 of plan §7.0."""
    if os.environ.get('CUDA_VISIBLE_DEVICES', '').strip():
        sys.exit('refused: run with CUDA_VISIBLE_DEVICES= (CPU oracle)')


def batch_doc(features: dict, snapshot: Path) -> dict:
    """The tokenizer's padded batch as the Rust side reads it."""
    mask = features['attention_mask']
    doc = {
        'ids': features['input_ids'].tolist(),
        'lengths': [int(v) for v in mask.sum(dim=1)],
        'snapshot': str(snapshot),
    }
    if 'token_type_ids' in features:
        doc['type_ids'] = features['token_type_ids'].tolist()
    return doc


def toxic(snapshot: Path) -> tuple[dict, dict]:
    """Run the toxicity classifier on the fixed texts; return the batch document and outputs."""
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer, pipeline

    tok = AutoTokenizer.from_pretrained(snapshot)
    model = AutoModelForSequenceClassification.from_pretrained(snapshot, dtype=torch.float32)
    model.eval()
    pipe = pipeline(
        'text-classification',
        model=model,
        tokenizer=tok,
        top_k=None,
        truncation=True,
        max_length=512,
        device=-1,
    )
    labels = [model.config.id2label[i] for i in range(model.config.num_labels)]
    scores = []
    for result in cast(list[list[dict[str, Any]]], pipe(TEXTS)):
        by_label = {r['label']: r['score'] for r in result}
        scores.append([by_label[name] for name in labels])
    features = tok(TEXTS, padding=True, truncation=True, max_length=512, return_tensors='pt')
    with torch.no_grad():
        logits = model(**features).logits
    return batch_doc(features, snapshot), {'logits': logits, 'scores': torch.tensor(scores)}


def rerank(snapshot: Path) -> tuple[dict, dict]:
    """Score the fixed query/text pairs with the cross-encoder; return its document and outputs."""
    import torch
    from sentence_transformers import CrossEncoder

    encoder = CrossEncoder(str(snapshot), device='cpu', max_length=512)
    pairs = [[QUERY, text] for text in TEXTS]
    scores = encoder.predict(pairs, convert_to_tensor=True)
    features = encoder.tokenizer(
        [p[0] for p in pairs],
        [p[1] for p in pairs],
        padding=True,
        truncation='longest_first',
        max_length=512,
        return_tensors='pt',
    )
    with torch.no_grad():
        logits = encoder.model(**features).logits
    return batch_doc(features, snapshot), {'logits': logits, 'scores': scores.reshape(-1, 1)}


def embed(snapshot: Path) -> tuple[dict, dict]:
    """Embed the fixed texts with the sentence-transformer; return its document and outputs."""
    import torch
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(str(snapshot), device='cpu')
    vectors = model.encode(TEXTS, convert_to_tensor=True)
    features = model.tokenize(TEXTS)
    return batch_doc(features, snapshot), {'embedding': torch.as_tensor(vectors)}


def main() -> None:
    """Write the reference outputs of the real models for the chosen snapshots under ``--out``."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--manifest', type=Path, help='write the outputs sha256 lines here')
    ap.add_argument('--threads', type=int, default=4, help='torch CPU threads (the host is shared)')
    args = ap.parse_args()
    refuse_gpu()

    import torch

    torch.set_num_threads(args.threads)
    lines = []
    for name, run, snapshot in (
        ('toxic-bert', toxic, TOXIC),
        ('ms-marco-minilm', rerank, RERANK),
        ('all-minilm-l6', embed, MINILM),
    ):
        doc, tensors = run(snapshot)
        lines += write_case(args.out, name, doc, tensors)
    write_manifest(args.manifest, lines)


def write_case(root: Path, name: str, doc: dict, tensors: dict) -> list[str]:
    """Writes ``<root>/<name>/inputs.json`` and ``outputs.safetensors`` (FP32).

    Returns:
        The two files' ``<sha256>  <path under root>`` manifest lines.
    """
    from safetensors.torch import save_file

    target = root / name
    target.mkdir(parents=True, exist_ok=True)
    (target / 'inputs.json').write_text(json.dumps(doc, sort_keys=True) + '\n')
    out = target / 'outputs.safetensors'
    save_file({k: v.detach().float().contiguous() for k, v in tensors.items()}, str(out))
    lines = []
    for path in (target / 'inputs.json', out):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f'{digest}  {path.relative_to(root).as_posix()}')
    return lines


def write_manifest(path: Path | None, lines: list[str]) -> None:
    """Writes the manifest lines to ``path``, the committed file, when one is given."""
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(lines) + '\n')


if __name__ == '__main__':
    main()
