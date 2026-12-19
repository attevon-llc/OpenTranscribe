#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "gliner==0.2.30",
#   "numpy==2.4.6",
#   "safetensors==0.8.0",
#   "sentence-transformers==5.7.0",
#   "torch==2.11.0",
#   "transformers==5.10.4",
# ]
# ///
r"""O-relpos-enc: MPNet and DeBERTa-v2 references, FP32 CPU (RF-E3).

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 scripts/bench/run-in-v070.sh -I \\
        scripts/bench/encoder_oracle/relpos_refs.py tiny \\
        --out engine/crates/ot-encoder/tests/fixtures/tiny-relpos

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 \\
    HF_HOME=<main checkout>/.claude/work/model-parity/hf-home \\
        scripts/bench/run-in-v070.sh -I scripts/bench/encoder_oracle/relpos_refs.py real \\
        --out <main checkout>/.claude/work/model-parity/encoder-relpos \\
        --manifest engine/crates/ot-encoder/tests/fixtures/real-relpos/MANIFEST.sha256

``tiny`` writes two seeded models the CPU tests run, with the oracle beside each
(``oracle/inputs.json``, ``oracle/activations.safetensors`` FP32: ``emb``, ``layer<k>``, then the
head's ``embedding`` or ``hidden``), as ``tiny_bert.py`` does for the BERT family:

| dir | architecture | head | real model it mirrors |
|---|---|---|---|
| mpnet-st | MPNetModel (32 relative buckets) in a SentenceTransformer | mean + Normalize | all-mpnet-base-v2 |
| deberta-gliner | DebertaV2Model (shared keys, p2c/c2p, log buckets, ``norm_rel_ebd``) inside gliner's ``UniEncoderSpanModel``, saved in GLiNER's layout | last hidden state; span logits | gliner-pii-base-v1.0 |

The MPNet rows reach 40 tokens, so the relative bias crosses into its logarithmic buckets; the
DeBERTa model has 8 position buckets, so its rows of 14 do too. The DeBERTa snapshot is written as
GLiNER stores it (``gliner_config.json`` with the backbone's ``encoder_config``, weights under
``token_rep_layer.bert_layer.model.``) with gliner's own span head beside them (BiLSTM,
``SpanMarkerV0``, prompt projection; seeded apart, so the backbone is unchanged), so the tests run
the exporter path the real checkpoint takes. ``oracle/span.json`` and ``oracle/span.safetensors``
are ``UniEncoderSpanModel.forward``'s logits on prompt-and-words rows, one row per call as
``predict_entities`` makes them, with words of one, several and no sub-tokens.

``real`` runs the production calls on CPU and writes outside git (plan section 7.0 rule 4); the
sha256 lines of what it writes go to ``--manifest``, the committed file:

- ``mpnet-w128`` / ``mpnet-w384``: ``SentenceTransformer("all-mpnet-base-v2").encode`` at the
  app's 128-token window (``oracle_embed.py``: the 64 EQ-100 probe texts and 32 chunks) and at the
  model's own 384 (8 chunks), each ``inputs.json`` (the padded ids and lengths the tokenizer made)
  and ``outputs.safetensors`` (``embedding``);
- ``gliner-backbone``: GLiNER-PII's DeBERTa backbone on the ids GLiNER itself feeds it from
  ``predict_entities`` with Presidio's configuration (250-character chunks, the app's labels)
  over 12 PII-300 sentences and six chunks of an E21-5 transcript,
  captured by a forward hook on the ``DebertaV2Model``; ``outputs.safetensors`` holds ``emb``,
  ``layer<k>`` and ``hidden`` (the last layer) ``[rows, seq, d]`` of the padded batch, and the
  hook's last hidden state equals the batch's at every valid token (checked here);
- ``gliner-long``: the same on four 1,800-character spans of E21-5 transcripts (rows of 400+
  tokens: DeBERTa's logarithmic buckets, the 512-token pass and its attention chunks).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

# The shared helpers: under -I the script's own directory is not on the path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import real_refs as rr
import tiny_bert as tb

SEED = 20261206
D, HEADS, FFN, LAYERS = 32, 4, 64, 2
MPNET_VOCAB, MPNET_MAX_POS, MPNET_LENGTHS = 64, 64, (40, 23, 9)
DEBERTA_VOCAB, DEBERTA_LENGTHS, DEBERTA_BUCKETS = 64, (14, 9, 4), 8
GLINER_PREFIX = 'token_rep_layer.bert_layer.model.'

HF_HUB = rr.pc.work_dir() / 'hf-home' / 'hub'
MPNET = HF_HUB / (
    'models--sentence-transformers--all-mpnet-base-v2/snapshots/'
    'e8c3b32edf5434bc2275fc9bab85f82640a19130'
)
GLINER_REPO = 'knowledgator/gliner-pii-base-v1.0'
GLINER_REVISION = '61726e0ad791dcab3e29339bbec3ad42ded65641'
INPUTS = rr.pc.inputs_dir()
PII = Path(__file__).resolve().parents[3] / 'backend/tests/fixtures/model_parity/pii_synthetic.json'
# The app's GLiNERRecognizer: its entity mapping's keys are the labels
# (v0.7.0's redaction/detectors/pii_presidio.py, frozen in scripts/bench/pii_oracle/v070_analyzer.py),
# threshold 0.30 and 250-character
# chunks are Presidio's defaults (presidio_analyzer/predefined_recognizers/ner/gliner_recognizer.py).
GLINER_LABELS = ['person', 'name', 'organization', 'address', 'location']
CHUNK_CHARS = 250
LONG_CHARS = 1800


def mpnet_tiny(out: Path) -> None:
    """Write the seeded tiny MPNet model and its oracle outputs under ``out``."""
    import torch
    from sentence_transformers import SentenceTransformer
    from sentence_transformers.models import Normalize, Pooling, Transformer
    from transformers import MPNetConfig, MPNetModel

    torch.manual_seed(SEED)
    config = MPNetConfig(
        vocab_size=MPNET_VOCAB,
        hidden_size=D,
        num_attention_heads=HEADS,
        intermediate_size=FFN,
        num_hidden_layers=LAYERS,
        max_position_embeddings=MPNET_MAX_POS,
        hidden_act='gelu',
        layer_norm_eps=1e-5,
        pad_token_id=1,
        relative_attention_num_buckets=32,
        attention_probs_dropout_prob=0.0,
        hidden_dropout_prob=0.0,
    )
    base = MPNetModel(config, add_pooling_layer=False).eval()
    tb.randomise(base, SEED)
    with torch.no_grad():
        # Large enough that a wrong bucket moves the scores visibly.
        table = base.encoder.relative_attention_bias.weight
        table.copy_(torch.randn(table.shape, generator=torch.Generator().manual_seed(SEED + 3)))
    target = out / 'mpnet-st'
    tmp = out / '.mpnet-base'
    base.save_pretrained(tmp)
    st = SentenceTransformer(
        modules=[Transformer(str(tmp)), Pooling(D, pooling_mode='mean'), Normalize()], device='cpu'
    )
    st.save(str(target), safe_serialization=True)
    shutil.rmtree(tmp)
    g = torch.Generator().manual_seed(SEED + 1)
    seq = max(MPNET_LENGTHS)
    ids = [
        [0]
        + [int(v) for v in torch.randint(3, MPNET_VOCAB, (n - 1,), generator=g)]
        + [1] * (seq - n)
        for n in MPNET_LENGTHS
    ]
    doc = {'ids': ids, 'lengths': list(MPNET_LENGTHS)}
    reloaded = SentenceTransformer(str(target), device='cpu').eval()
    with torch.no_grad():
        stages, kwargs = tb.forward_base(reloaded[0].auto_model, doc)
        features = {k: v for k, v in kwargs.items() if k != 'output_hidden_states'}
        stages['embedding'] = reloaded(features)['sentence_embedding']
    tb.finish(target, doc, stages)


def deberta_config() -> Any:
    """Return the tiny DeBERTa-v2 config shared by the oracle and the model."""
    from transformers import DebertaV2Config

    # Accepted by DebertaV2Config at runtime; its type stubs do not list them.
    relative_options: dict[str, Any] = {
        'position_buckets': DEBERTA_BUCKETS,
        'norm_rel_ebd': 'layer_norm',
        'share_att_key': True,
    }
    return DebertaV2Config(
        vocab_size=DEBERTA_VOCAB,
        hidden_size=D,
        num_attention_heads=HEADS,
        intermediate_size=FFN,
        num_hidden_layers=LAYERS,
        max_position_embeddings=64,
        max_relative_positions=-1,
        **relative_options,
        relative_attention=True,
        pos_att_type=['p2c', 'c2p'],
        position_biased_input=False,
        type_vocab_size=0,
        layer_norm_eps=1e-7,
        hidden_act='gelu',
        pad_token_id=0,
        attention_probs_dropout_prob=0.0,
        hidden_dropout_prob=0.0,
    )


def deberta_tiny(out: Path) -> None:
    """Write the seeded tiny DeBERTa-v2 model and its oracle outputs under ``out``."""
    import torch
    from safetensors.torch import save_file
    from transformers import DebertaV2Model

    torch.manual_seed(SEED + 10)
    config = deberta_config()
    model = DebertaV2Model(config).eval()
    tb.randomise(model, SEED + 10)
    target = out / 'deberta-gliner'
    target.mkdir(parents=True)
    span = span_model(config, model)
    tensors = {k: v.detach().contiguous() for k, v in span.state_dict().items()}
    save_file(tensors, str(target / 'model.safetensors'), metadata={'format': 'pt'})
    gliner = {
        'model_type': 'gliner',
        'model_name': 'tiny-deberta-v2',
        'encoder_config': config.to_dict(),
        **SPAN_CONFIG,
    }
    (target / 'gliner_config.json').write_text(json.dumps(gliner, indent=2, sort_keys=True) + '\n')
    g = torch.Generator().manual_seed(SEED + 11)
    seq = max(DEBERTA_LENGTHS)
    ids = [
        [1]
        + [int(v) for v in torch.randint(3, DEBERTA_VOCAB, (n - 1,), generator=g)]
        + [0] * (seq - n)
        for n in DEBERTA_LENGTHS
    ]
    doc = {'ids': ids, 'lengths': list(DEBERTA_LENGTHS)}
    with torch.no_grad():
        stages, _ = tb.forward_base(model, doc)
    stages['hidden'] = stages[f'layer{LAYERS - 1}'].clone()
    tb.finish(target, doc, stages)
    span_oracle(span, target / 'oracle')


# The span head of the tiny GLiNER (gliner 0.2.30 ``UniEncoderSpanConfig``): GLiNER-PII's
# variant at the tiny width, ``<<ENT>>`` as id 5 and ``<<SEP>>`` as id 6.
SPAN_CONFIG: dict[str, Any] = {
    'span_mode': 'markerV0',
    'max_width': 4,
    'class_token_index': 5,
    'hidden_size': D,
    'subtoken_pooling': 'first',
    'embed_ent_token': True,
    'num_rnn_layers': 1,
    'fuse_layers': False,
    'post_fusion_schema': None,
    'labels_encoder': None,
    'labels_decoder': None,
    'dropout': 0.0,
}
# Rows of ``[CLS] (<<ENT>> label)* <<SEP>> words [SEP]``: label count, word sub-token counts (0:
# a word the tokenizer dropped).
SPAN_ROWS = [
    (2, [1, 2, 1, 1, 3, 1]),
    (3, [1, 1, 0, 2, 1]),
    (1, [2]),
    (3, [1, 1, 1, 1, 1, 1, 1, 2, 1]),
]


def span_model(config: Any, backbone: Any) -> Any:
    """Build GLiNER's own ``UniEncoderSpanModel`` around ``backbone`` with its head seeded."""
    import torch
    from gliner.config import UniEncoderSpanConfig
    from gliner.modeling.base import UniEncoderSpanModel

    cfg = UniEncoderSpanConfig(
        model_name='tiny-deberta-v2', encoder_config=config.to_dict(), fine_tune=True,
        **SPAN_CONFIG,
    )  # fmt: skip # hand-wrapped call kept readable
    model = UniEncoderSpanModel(cfg, from_pretrained=False).eval()
    model.token_rep_layer.bert_layer.model.load_state_dict(backbone.state_dict())
    g = torch.Generator().manual_seed(SEED + 12)
    with torch.no_grad():
        for name, p in sorted(model.named_parameters()):
            if 'bert_layer' not in name:
                p.copy_((0.1 if p.dim() == 1 else 0.3) * torch.randn(p.shape, generator=g))
    return model


def span_oracle(model: Any, oracle: Path) -> None:
    """Run ``UniEncoderSpanModel.forward`` on ``SPAN_ROWS`` and write the span reference files.

    Each row is a separate call, as ``predict_entities`` runs it. Writes ``span.json`` (ids,
    word starts) and ``span.safetensors`` (every row's ``[words][max_width][labels]`` logits,
    concatenated).
    """
    import torch
    from gliner.data_processing.utils import prepare_span_idx
    from safetensors.torch import save_file

    ent, sep, k = SPAN_CONFIG['class_token_index'], 6, SPAN_CONFIG['max_width']
    g = torch.Generator().manual_seed(SEED + 13)

    def word() -> int:
        return int(torch.randint(7, DEBERTA_VOCAB, (1,), generator=g))

    rows, logits = [], []
    for labels, subtokens in SPAN_ROWS:
        ids: list[int] = [1]
        mask: list[int] = [0]
        starts: list[int | None] = []
        for _ in range(labels):
            ids += [ent, word()]
            mask += [0, 0]
        ids.append(sep)
        mask.append(0)
        for w, n in enumerate(subtokens):
            starts.append(len(ids) if n else None)
            ids += [word() for _ in range(n)]
            mask += [w + 1] + [0] * (n - 1) if n else []
        ids.append(2)
        mask.append(0)
        n_words = len(subtokens)
        span_idx = prepare_span_idx(n_words, k).unsqueeze(0)
        span_mask = span_idx[..., 1] < n_words
        with torch.no_grad():
            out = model(
                input_ids=torch.tensor([ids]),
                attention_mask=torch.ones(1, len(ids), dtype=torch.long),
                words_mask=torch.tensor([mask]),
                text_lengths=torch.tensor([[n_words]]),
                span_idx=span_idx,
                span_mask=span_mask,
            )
        logits.append(out.logits[0].reshape(-1))
        rows.append({'ids': ids, 'words': starts})
    (oracle / 'span.json').write_text(json.dumps({'rows': rows, 'max_width': k}) + '\n')
    save_file({'logits': torch.cat(logits).contiguous()}, str(oracle / 'span.safetensors'))


def tiny(args: argparse.Namespace) -> None:
    """Rebuild the tiny models and their oracle in a clean ``args.out``."""
    if args.out.exists():
        shutil.rmtree(args.out)
    args.out.mkdir(parents=True)
    mpnet_tiny(args.out)
    deberta_tiny(args.out)
    tb.write_manifest(args.out)


def padded(rows: list[list[int]], pad: int) -> dict:
    """Right-pad ``rows`` of token ids with ``pad`` and return the ids with the true lengths."""
    seq = max(len(r) for r in rows)
    return {'ids': [r + [pad] * (seq - len(r)) for r in rows], 'lengths': [len(r) for r in rows]}


def mpnet_real(window: int, texts: list[str]) -> tuple[dict, dict]:
    """Run the real all-mpnet-base-v2 model on ``texts`` at ``window`` tokens; return its tensors and metadata."""
    import torch
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(str(MPNET), device='cpu')
    model.max_seq_length = window
    vectors = model.encode(texts, batch_size=32, convert_to_tensor=True)
    features = model.tokenize(texts)
    mask = features['attention_mask']
    rows = [
        ids[: int(m.sum())].tolist() for ids, m in zip(features['input_ids'], mask, strict=True)
    ]
    doc = padded(rows, 1)
    doc['snapshot'] = str(MPNET)
    doc['max_seq_length'] = window
    return doc, {'embedding': torch.as_tensor(vectors)}


def chunks(text: str, size: int) -> list[str]:
    """Split ``text`` into consecutive ``size``-character chunks, dropping blank ones."""
    return [text[i : i + size] for i in range(0, len(text), size) if text[i : i + size].strip()]


def gliner_texts() -> list[str]:
    """12 PII-300 sentences and six 250-character chunks of an E21-5 transcript (Presidio's)."""
    sentences = json.loads(PII.read_text())['sentences'][:12]
    texts = [s['text'] for s in sentences]
    # An E21-5 transcript, as EQ-100 cut it, in Presidio's 250-character chunks.
    e21 = json.loads((INPUTS / 'embed_inputs.json').read_text())['chunks'][0]['text']
    return texts + chunks(e21, CHUNK_CHARS)[:6]


def gliner_long_texts() -> list[str]:
    """Four 1,800-character E21-5 spans: rows of 400+ tokens, past DeBERTa's linear buckets."""
    spans = json.loads((INPUTS / 'embed_inputs.json').read_text())['chunks'][1:5]
    return [c['text'][:LONG_CHARS] for c in spans]


def gliner_real(texts: list[str]) -> tuple[dict, dict]:
    """Run the real GLiNER backbone on ``texts``; return its captured tensors and metadata."""
    import torch
    from gliner import GLiNER

    model = GLiNER.from_pretrained(
        GLINER_REPO, revision=GLINER_REVISION, local_files_only=True, map_location='cpu'
    )
    model.eval()
    backbone = next(m for m in model.modules() if type(m).__name__ == 'DebertaV2Model')
    captured = []

    def hook(_module: Any, args: tuple[Any, ...], kwargs: Any, output: Any) -> None:
        ids = kwargs.get('input_ids', args[0] if args else None)
        captured.append((ids.clone(), kwargs['attention_mask'].clone(), output[0].clone()))

    handle = backbone.register_forward_hook(hook, with_kwargs=True)
    with torch.no_grad():
        for text in texts:
            model.predict_entities(
                text, GLINER_LABELS, threshold=0.30, flat_ner=False, multi_label=True
            )
    handle.remove()
    rows = []
    for ids, mask, _ in captured:
        if ids.shape[0] != 1:
            raise SystemExit(f'expected one row per predict_entities call, got {ids.shape[0]}')
        rows.append(ids[0, : int(mask[0].sum())].tolist())
    doc = padded(rows, 0)
    ids = torch.tensor(doc['ids'])
    mask = torch.tensor([[1] * n + [0] * (ids.shape[1] - n) for n in doc['lengths']])
    with torch.no_grad():
        out = backbone(input_ids=ids, attention_mask=mask, output_hidden_states=True)
    stages = {'emb': out.hidden_states[0]}
    for k, h in enumerate(out.hidden_states[1:]):
        stages[f'layer{k}'] = h
    last = f'layer{len(out.hidden_states) - 2}'
    for r, (_, _, alone) in enumerate(captured):
        n = doc['lengths'][r]
        if not torch.allclose(stages[last][r, :n], alone[0, :n], atol=1e-4, rtol=0):
            raise SystemExit(f'row {r}: the padded batch differs from what GLiNER computed')
    stages['hidden'] = stages[last].clone()
    doc['labels'] = GLINER_LABELS
    doc['texts'] = texts
    doc['repo'] = GLINER_REPO
    doc['revision'] = GLINER_REVISION
    return doc, stages


def real(args: argparse.Namespace) -> None:
    """Write the real-model oracle outputs into ``args.out``."""
    embed = json.loads((INPUTS / 'embed_inputs.json').read_text())
    long_chunks = [c['text'] for c in embed['chunks'][:8]]
    jobs = [
        ('mpnet-w128', lambda: mpnet_real(128, embed['probe'] + [c['text'] for c in embed['chunks'][:32]])),
        ('mpnet-w384', lambda: mpnet_real(384, long_chunks)),
        ('gliner-backbone', lambda: gliner_real(gliner_texts())),
        ('gliner-long', lambda: gliner_real(gliner_long_texts())),
    ]  # fmt: skip # hand-aligned literal layout
    lines = []
    for name, run in jobs:
        doc, tensors = run()
        lines += rr.write_case(args.out, name, doc, tensors)
        print(
            f'{name}: {len(doc["lengths"])} rows, lengths {min(doc["lengths"])}..{max(doc["lengths"])}'
        )
    rr.write_manifest(args.manifest, lines)


def main() -> None:
    """Parse the command line and run the ``tiny`` or ``real`` command."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest='command', required=True)
    t = sub.add_parser('tiny', help='the seeded tiny models and their oracle (committed)')
    t.add_argument('--out', type=Path, required=True)
    r = sub.add_parser('real', help='all-mpnet-base-v2 and the GLiNER-PII backbone (outside git)')
    r.add_argument('--out', type=Path, required=True)
    r.add_argument('--manifest', type=Path, help='write the outputs sha256 lines here')
    for p in (t, r):
        p.add_argument('--threads', type=int, default=4, help='torch CPU threads (shared host)')
    args = ap.parse_args()
    tb.refuse_gpu()

    import torch

    torch.set_num_threads(args.threads)
    torch.use_deterministic_algorithms(True)
    {'tiny': tiny, 'real': real}[args.command](args)


if __name__ == '__main__':
    main()
