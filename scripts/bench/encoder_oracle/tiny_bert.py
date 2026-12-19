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
r"""O-tiny-enc: seeded tiny BERT-family checkpoints and their FP32 activations (RF-E1), CPU only.

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 backend/venv/bin/python -I \
        scripts/bench/encoder_oracle/tiny_bert.py --out engine/crates/ot-encoder/tests/fixtures/tiny

Writes one directory per model under ``--out``, each a Hugging Face snapshot the Rust exporter
reads (``config.json``, ``model.safetensors``; plus ``modules.json`` and the module folders for
the sentence-transformers models) and the oracle beside it:

- ``oracle/inputs.json``: the padded token ids (right padding), the token type ids where the
  family has them, and the valid length of every row;
- ``oracle/activations.safetensors`` (FP32): ``emb`` (the embedding layer's output) and
  ``layer<k>`` for every layer, ``[rows, seq, d]``; then the head: ``logits`` and ``scores``
  for a classifier (``scores`` after the pipeline's activation, plus ``predict`` for the
  cross-encoder) or ``embedding`` for a sentence-transformers model.

The models and what each stands in for:

| dir | architecture | head | real model it mirrors |
|---|---|---|---|
| bert-cls | BertForSequenceClassification, multi-label | pooler + sigmoid | unitary/toxic-bert |
| bert-ce | BertForSequenceClassification, 1 label | pooler, raw logit | ms-marco-MiniLM-L-6-v2 |
| bert-st | BertModel | mean + Normalize | all-MiniLM-L6-v2 |
| roberta-cls | XLMRobertaForSequenceClassification | dense + tanh + softmax | multilingual-toxic-xlm-roberta |
| roberta-st | RobertaModel | cls + Normalize | (exercises cls pooling) |
| distilbert-cls | DistilBertForSequenceClassification | pre_classifier + ReLU + softmax | (DistilBERT head) |
| distilbert-st | DistilBertModel | mean + Dense(tanh) | distiluse-base-multilingual-cased-v1 |

Torch runs on the CPU with a bounded thread count; no GPU is touched. Reruns are byte-equal.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

SEED = 20261205
D, HEADS, FFN, LAYERS, VOCAB, MAX_POS = 32, 4, 64, 2, 64, 40
LENGTHS = (11, 7, 4)  # three rows, right-padded to the first


def refuse_gpu() -> None:
    """The oracle is CPU only: a visible device means the caller forgot rule 4 of plan §7.0."""
    if os.environ.get('CUDA_VISIBLE_DEVICES', '').strip():
        sys.exit('refused: run with CUDA_VISIBLE_DEVICES= (CPU oracle)')


def common(kind: str) -> dict:
    """Return the config fields shared by every tiny encoder of the given architecture ``kind``."""
    base = {
        'hidden_act': 'gelu',
        'max_position_embeddings': MAX_POS,
        'vocab_size': VOCAB,
        'attention_probs_dropout_prob': 0.0,
        'hidden_dropout_prob': 0.0,
    }
    if kind == 'distilbert':
        return {
            **base,
            'model_type': 'distilbert',
            'dim': D,
            'n_heads': HEADS,
            'hidden_dim': FFN,
            'n_layers': LAYERS,
            'activation': 'gelu',
            'pad_token_id': 0,
            'dropout': 0.0,
            'attention_dropout': 0.0,
        }
    return {
        **base,
        'model_type': kind,
        'hidden_size': D,
        'num_attention_heads': HEADS,
        'intermediate_size': FFN,
        'num_hidden_layers': LAYERS,
        'layer_norm_eps': 1e-12 if kind == 'bert' else 1e-5,
        'type_vocab_size': 2 if kind == 'bert' else 1,
        'pad_token_id': 0 if kind == 'bert' else 1,
    }


def randomise(model: Any, seed: int) -> None:
    """Weights far from the default init, so attention and the norms do real work."""
    import torch

    g = torch.Generator().manual_seed(seed)
    with torch.no_grad():
        for name, p in sorted(model.named_parameters()):
            noise = torch.randn(p.shape, generator=g)
            if 'LayerNorm' in name or 'layer_norm' in name or name.endswith('norm.weight'):
                p.copy_(1.0 + 0.1 * noise if name.endswith('weight') else 0.1 * noise)
            elif p.dim() == 1:
                p.copy_(0.1 * noise)
            else:
                p.copy_(0.25 * noise)


def inputs(kind: str, seed: int) -> dict:
    """Right-padded ids; the first token is a fixed "[CLS]" id, BERT rows carry two segments."""
    import torch

    g = torch.Generator().manual_seed(seed)
    pad = 1 if kind == 'roberta' else 0
    seq = max(LENGTHS)
    ids, types = [], []
    for n in LENGTHS:
        row = [2] + [int(v) for v in torch.randint(3, VOCAB, (n - 1,), generator=g)]
        ids.append(row + [pad] * (seq - n))
        types.append([0] * (n // 2) + [1] * (n - n // 2) + [0] * (seq - n))
    doc = {'ids': ids, 'lengths': list(LENGTHS)}
    if kind == 'bert':
        doc['type_ids'] = types
    return doc


def forward_base(base: Any, doc: dict) -> tuple[dict[str, Any], dict[str, Any]]:
    """Hidden states of the bare encoder: ``emb`` and one entry per layer."""
    import torch

    ids = torch.tensor(doc['ids'])
    mask = torch.tensor([[1] * n + [0] * (ids.shape[1] - n) for n in doc['lengths']])
    kwargs = {'input_ids': ids, 'attention_mask': mask, 'output_hidden_states': True}
    if 'type_ids' in doc:
        kwargs['token_type_ids'] = torch.tensor(doc['type_ids'])
    out = base(**kwargs)
    stages = {'emb': out.hidden_states[0]}
    for k, h in enumerate(out.hidden_states[1:]):
        stages[f'layer{k}'] = h
    return stages, kwargs


def make_classifier(kind: str, labels: int, problem: str | None, seed: int) -> Any:
    """Build a seeded, randomly initialised tiny sequence classifier of architecture ``kind``."""
    import torch
    from transformers import (
        BertConfig,
        BertForSequenceClassification,
        DistilBertConfig,
        DistilBertForSequenceClassification,
        XLMRobertaConfig,
        XLMRobertaForSequenceClassification,
    )

    classes = {
        'bert': (BertConfig, BertForSequenceClassification),
        'roberta': (XLMRobertaConfig, XLMRobertaForSequenceClassification),
        'distilbert': (DistilBertConfig, DistilBertForSequenceClassification),
    }
    config_cls, model_cls = classes[kind]
    extra: dict[str, Any] = {'num_labels': labels, 'id2label': {i: f'L{i}' for i in range(labels)}}
    extra['label2id'] = {v: k for k, v in extra['id2label'].items()}
    if problem:
        extra['problem_type'] = problem
    cfg = {k: v for k, v in common(kind).items() if k != 'model_type'}
    config = config_cls(**cfg, **extra)
    torch.manual_seed(seed)
    model = model_cls(config).eval()
    model.config._attn_implementation = 'eager'
    randomise(model, seed)
    return model


def make_base(kind: str, seed: int) -> Any:
    """Build a seeded, randomly initialised tiny encoder (no head) of architecture ``kind``."""
    import torch
    from transformers import (
        BertConfig,
        BertModel,
        DistilBertConfig,
        DistilBertModel,
        RobertaConfig,
        RobertaModel,
    )

    classes = {
        'bert': (BertConfig, BertModel),
        'roberta': (RobertaConfig, RobertaModel),
        'distilbert': (DistilBertConfig, DistilBertModel),
    }
    config_cls, model_cls = classes[kind]
    cfg = {k: v for k, v in common(kind).items() if k != 'model_type'}
    torch.manual_seed(seed)
    extra = {} if kind == 'distilbert' else {'add_pooling_layer': False}
    model = model_cls(config_cls(**cfg), **extra).eval()
    model.config._attn_implementation = 'eager'
    randomise(model, seed)
    return model


def classifier_case(
    out: Path, name: str, kind: str, labels: int, problem: Any, seed: int, ce: bool = False
) -> None:
    """Write one tiny classifier case (weights, fixtures, expected outputs) under ``out/name``."""
    import torch

    model = make_classifier(kind, labels, problem, seed)
    if ce:
        model.config.sbert_ce_default_activation_function = 'torch.nn.modules.linear.Identity'
    target = out / name
    model.save_pretrained(target)
    doc = inputs(kind, seed + 1)
    base = getattr(model, {'bert': 'bert', 'roberta': 'roberta', 'distilbert': 'distilbert'}[kind])
    with torch.no_grad():
        stages, kwargs = forward_base(base, doc)
        logits = model(**{k: v for k, v in kwargs.items() if k != 'output_hidden_states'}).logits
    stages['logits'] = logits
    # The text-classification pipeline's default `function_to_apply`
    # (transformers/pipelines/text_classification.py:184-189).
    if model.config.problem_type == 'multi_label_classification' or model.config.num_labels == 1:
        stages['scores'] = torch.sigmoid(logits)
    else:
        stages['scores'] = torch.softmax(logits, dim=-1)
    if ce:
        from sentence_transformers import CrossEncoder

        enc = CrossEncoder(str(target), device='cpu')
        enc.model.config._attn_implementation = 'eager'
        with torch.no_grad():
            features = {k: v for k, v in kwargs.items() if k != 'output_hidden_states'}
            raw = enc.model(**features).logits
        stages['predict'] = enc.activation_fn(raw)
    finish(target, doc, stages)


def st_case(
    out: Path, name: str, kind: str, pooling: str, normalize: bool, dense: int, seed: int
) -> None:
    """Write one tiny sentence-transformer case (pooling, dense, normalize) under ``out/name``."""
    import torch
    from sentence_transformers import SentenceTransformer
    from sentence_transformers.models import Dense, Normalize, Pooling, Transformer

    base = make_base(kind, seed)
    target = out / name
    tmp = out / f'.{name}-base'
    base.save_pretrained(tmp)
    modules = [Transformer(str(tmp)), Pooling(D, pooling_mode=pooling)]
    if dense:
        layer = Dense(D, dense, activation_function=torch.nn.Tanh())
        randomise(layer, seed + 7)
        modules.append(layer)
    if normalize:
        modules.append(Normalize())
    st = SentenceTransformer(modules=modules, device='cpu')
    st.save(str(target), safe_serialization=True)
    shutil.rmtree(tmp)
    doc = inputs(kind, seed + 1)
    reloaded = SentenceTransformer(str(target), device='cpu').eval()
    reloaded[0].auto_model.config._attn_implementation = 'eager'
    with torch.no_grad():
        stages, kwargs = forward_base(reloaded[0].auto_model, doc)
        features = {k: v for k, v in kwargs.items() if k != 'output_hidden_states'}
        stages['embedding'] = reloaded(features)['sentence_embedding']
    finish(target, doc, stages)


def finish(target: Path, doc: dict, stages: dict) -> None:
    """Strip generated clutter from a case, then write its input document, stages and manifest."""
    from safetensors.torch import save_file

    for junk in ('README.md', 'generation_config.json', 'tokenizer.json', 'tokenizer_config.json'):
        (target / junk).unlink(missing_ok=True)
    # sentence-transformers writes its JSON without a final newline; the repository's
    # end-of-file hook would add one and break MANIFEST.sha256, so the oracle writes it.
    for path in target.rglob('*.json'):
        text = path.read_text()
        if not text.endswith('\n'):
            path.write_text(text + '\n')
    oracle = target / 'oracle'
    oracle.mkdir(parents=True, exist_ok=True)
    (oracle / 'inputs.json').write_text(json.dumps(doc, sort_keys=True) + '\n')
    tensors = {k: v.detach().float().contiguous() for k, v in stages.items()}
    save_file(tensors, str(oracle / 'activations.safetensors'), metadata={'format': 'pt'})


def write_manifest(directory: Path) -> None:
    """Write ``MANIFEST.sha256`` listing the SHA-256 of every file under ``directory``."""
    lines = []
    for p in sorted(directory.rglob('*')):
        if p.is_file() and p.name != 'MANIFEST.sha256':
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            lines.append(f'{digest}  {p.relative_to(directory).as_posix()}')
    (directory / 'MANIFEST.sha256').write_text('\n'.join(lines) + '\n')


def main() -> None:
    """Generate every tiny encoder oracle case under ``--out``."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--threads', type=int, default=2, help='torch CPU threads (the host is shared)')
    args = ap.parse_args()
    refuse_gpu()

    import torch

    torch.set_num_threads(args.threads)
    torch.use_deterministic_algorithms(True)
    if args.out.exists():
        shutil.rmtree(args.out)
    args.out.mkdir(parents=True)
    classifier_case(args.out, 'bert-cls', 'bert', 3, 'multi_label_classification', SEED)
    classifier_case(args.out, 'bert-ce', 'bert', 1, None, SEED + 10, ce=True)
    st_case(args.out, 'bert-st', 'bert', 'mean', True, 0, SEED + 20)
    classifier_case(args.out, 'roberta-cls', 'roberta', 2, None, SEED + 30)
    st_case(args.out, 'roberta-st', 'roberta', 'cls', True, 0, SEED + 40)
    classifier_case(args.out, 'distilbert-cls', 'distilbert', 2, None, SEED + 50)
    st_case(args.out, 'distilbert-st', 'distilbert', 'mean', False, 24, SEED + 60)
    write_manifest(args.out)


if __name__ == '__main__':
    main()
