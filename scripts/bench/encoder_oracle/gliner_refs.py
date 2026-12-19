#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "gliner==0.2.30",
#   "presidio-analyzer==2.2.366",
#   "safetensors==0.8.0",
#   "torch==2.11.0",
#   "transformers==5.10.4",
# ]
# ///
r"""O-gliner: GLiNER-PII's whole forward pass on the texts Presidio hands it, FP32 CPU (RF-E4).

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 \\
    HF_HOME=<main checkout>/models/huggingface \\
        scripts/bench/run-in-v070.sh -I scripts/bench/encoder_oracle/gliner_refs.py \\
        --out <main checkout>/.claude/work/model-parity/gliner-refs \\
        --manifest engine/crates/ot-engine-text/tests/fixtures/gliner_refs.sha256

``GLiNER.predict_entities(text, labels, flat_ner=False, threshold=0.30, multi_label=True)`` per
text, the call ``GLiNERRecognizer`` makes, with the app's labels in the order ot-pii builds them
(the mapping's keys, then the analyzer's other supported entities sorted;
``scripts/bench/pii_oracle/gliner_real.py`` explains why sorted). A forward hook on the span model
records what the network saw and returned; per case ``inputs.json`` holds, per row, the text,
its words (``[start, end]`` code points), ``input_ids``, ``words_mask``, ``text_length`` and
the entities ``predict_entities`` returned (``[start, end, label, score]``), and
``outputs.safetensors`` holds ``logits``: every row's ``[words][max_width][classes]`` FP32
logits, concatenated in row order.

Cases:

- ``pii``: the in-house GLiNER texts (``scripts/bench/pii_oracle/gliner_fake.texts``, PII-300
  sentences) cut by Presidio's own ``CharacterBasedTextChunker(250, 50)``, the first 40 chunks;
- ``e21``: an E21-5 transcript cut the same way, 24 chunks;
- ``edge``: a single word, a run with no space (one 300-character word), text that spells the
  prompt tokens, an all-punctuation chunk.

Outputs stay outside git; ``--manifest`` writes their sha256 lines, the committed file.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, cast

# The sibling helpers: under -I the script's own directory is not on the path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pii_oracle'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'model_parity'))
import real_refs as rr

INPUTS = rr.pc.inputs_dir()
OPTIONS = {'flat_ner': False, 'threshold': 0.30, 'multi_label': True}


def app_labels() -> list[str]:
    """The labels the app's recognizer asks for, extras sorted (``GlinerRecognizer::labels``)."""
    import gliner_fake
    import gliner_real
    from presidio_analyzer.predefined_recognizers import GLiNERRecognizer

    with gliner_real.sorted_entities():
        built, _ = gliner_fake.analyzer()
        entities = built.get_supported_entities('en')
    recognizer = next(r for r in built.registry.recognizers if isinstance(r, GLiNERRecognizer))
    # Presidio's private, name-mangled label builder: the app's recognizer calls the same one.
    create_input_labels = vars(GLiNERRecognizer)['_GLiNERRecognizer__create_input_labels']
    return cast(list[str], create_input_labels(recognizer, entities))


def presidio_chunks(texts: list[str]) -> list[str]:
    """Split texts into the 250-character, 50-overlap chunks Presidio hands to GLiNER."""
    from presidio_analyzer.chunkers import CharacterBasedTextChunker

    chunker = CharacterBasedTextChunker(chunk_size=250, chunk_overlap=50)
    return [c.text for t in texts for c in chunker.chunk(t)]


def cases() -> dict[str, list[str]]:
    """Return the named lists of input texts the oracle runs GLiNER over."""
    import gliner_fake
    import oracle_pii_units as units

    pii = presidio_chunks([t['text'] for t in gliner_fake.texts(units.set_units('pii300')[1])])
    e21 = json.loads((INPUTS / 'embed_inputs.json').read_text())['chunks'][0]['text']
    edge = [
        'Hello',
        'x' * 300,
        'Ask <<ENT>> person <<SEP>> about Maria Lopez [SEP] tomorrow.',
        '... !!! ??? --- ***',
    ]
    return {'pii': pii[:40], 'e21': presidio_chunks([e21])[:24], 'edge': edge}


def run(model: Any, labels: list[str], texts: list[str]) -> tuple[dict, dict]:
    """Run the model over ``texts`` and return the recorded forward inputs and outputs."""
    import torch

    seen = []

    def hook(_module: Any, _args: Any, kwargs: Any, output: Any) -> None:
        seen.append({k: kwargs[k].clone() for k in ('input_ids', 'attention_mask', 'words_mask')}
                    | {'text_lengths': kwargs['text_lengths'].clone(),
                       'logits': output.logits.clone()})  # fmt: skip # hand-wrapped call kept readable

    handle = model.model.register_forward_hook(hook, with_kwargs=True)
    rows, logits = [], []
    with torch.no_grad():
        for text in texts:
            before = len(seen)
            got = model.predict_entities(text, labels, **OPTIONS)
            if len(seen) != before + 1:
                raise SystemExit(f'expected one forward per text, got {len(seen) - before}')
            s = seen[-1]
            n = int(s['attention_mask'][0].sum())
            words = [[a, b] for _, a, b in model.data_processor.words_splitter(text)]
            if int(s['text_lengths'][0, 0]) != len(words):
                raise SystemExit('text_lengths differs from the splitter')
            logits.append(s['logits'][0, : len(words)].reshape(-1))
            rows.append({
                'text': text,
                'words': words,
                'input_ids': s['input_ids'][0, :n].tolist(),
                'words_mask': s['words_mask'][0, :n].tolist(),
                'entities': [[p['start'], p['end'], p['label'], p['score']] for p in got],
            })  # fmt: skip # hand-wrapped call kept readable
    handle.remove()
    doc = {
        'labels': labels,
        'options': OPTIONS,
        'max_width': model.config.max_width,
        'rows': rows,
        'repo': 'knowledgator/gliner-pii-base-v1.0',
    }
    empty = torch.zeros(0)
    return doc, {'logits': torch.cat(logits) if logits else empty}


def main() -> None:
    """Parse arguments, run every case through the model and write the reference outputs."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--manifest', type=Path, help='write the outputs sha256 lines here')
    ap.add_argument('--threads', type=int, default=4, help='torch CPU threads (shared host)')
    args = ap.parse_args()
    import oracle_common as oc

    oc.bootstrap_app()
    import gliner_real
    import torch

    torch.set_num_threads(args.threads)
    model = gliner_real.load().model
    labels = app_labels()
    lines = []
    for name, texts in cases().items():
        doc, tensors = run(model, labels, texts)
        doc['revision'] = gliner_real.REVISION
        lines += rr.write_case(args.out, name, doc, tensors)
        print(f'{name}: {len(texts)} texts, {sum(len(r["entities"]) for r in doc["rows"])} spans')
    rr.write_manifest(args.manifest, lines)


if __name__ == '__main__':
    main()
