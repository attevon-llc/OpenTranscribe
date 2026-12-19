#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "numpy==2.4.6",
#   "safetensors==0.8.0",
#   "torch==2.11.0",
#   "transformers==5.10.4",
# ]
# ///
"""O-synth-T: `transformers` FP32 on the synthetic Whisper (WN plan section 3.1), CPU only.

    uv run scripts/bench/wn_oracle/oracle_synth_transformers.py --model DIR --out DIR

Writes, for the model of ``gen_synth_model.py``:

- ``inputs.safetensors``: the eight synthetic feature inputs (FP16-exact, stored as FP16) and
  their valid frame counts;
- ``activations.safetensors`` (FP32): for input 1 every stage listed in ``stage_activations``
  (a teacher-forced decoder pass over its greedy tokens, eager attention so the cross-attention
  probabilities exist), and the encoder output of inputs 2 to 4;
- ``greedy.json``: for all eight inputs the greedy tokens (CTranslate2's rules: suppress list,
  blank suppression at the first position, no timestamps), the smallest logit margin seen, and the
  token ids and timestamps from ``generate(return_token_timestamps=True)``;
- ``MANIFEST.sha256``.

Torch runs on the CPU with a bounded thread count; no GPU is touched.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from wn_common import (
    SYNTH_VALID_FRAMES,
    dump_json,
    refuse_forbidden_gpu,
    synth_features,
    write_manifest,
)

MAX_NEW_TOKENS = 40
FULL_INPUT = 1  # the input whose every activation is stored: full length, 40 greedy tokens
ENCODER_ONLY_INPUTS = (2, 3, 4)  # inputs whose encoder output is stored


def greedy(
    model: Any, enc: Any, prompt: list[int], suppress: list[int], begin: list[int], eot: int
) -> tuple[list[int], float]:
    """Greedy decode with the baseline's rules; returns ``(tokens, smallest margin)``."""
    import torch

    out, past, margin = list(prompt), None, float('inf')
    ids = torch.tensor([prompt])
    for step in range(MAX_NEW_TOKENS):
        res = model(
            encoder_outputs=(enc,), decoder_input_ids=ids, past_key_values=past, use_cache=True
        )
        past = res.past_key_values
        logits = res.logits[0, -1].clone()
        logits[suppress] = float('-inf')
        if step == 0:
            logits[begin] = float('-inf')
        top = torch.topk(logits, 2)
        margin = min(margin, float(top.values[0] - top.values[1]))
        token = int(top.indices[0])
        out.append(token)
        if token == eot:
            break
        ids = torch.tensor([[token]])
    return out[len(prompt) :], margin


def stage_activations(model: Any, features: Any, tokens: list[int]) -> dict:
    """Encoder and decoder activations of one input, channel-last as the kernels see them.

    Keys: ``conv1`` and ``conv2`` (after GELU), ``enc_in`` (conv2 plus positions),
    ``enc_layer<k>_out`` for every encoder layer, ``enc_out`` (after the final norm);
    ``dec_embed``, ``dec_layer<k>_out``, ``dec_out`` (after the final norm), ``dec_cross_attn<k>``
    (``[heads, T, 1500]`` probabilities) and ``logits``, for a teacher-forced pass over ``tokens``.
    """
    import torch
    import torch.nn.functional as F

    enc = model.model.encoder
    dec_model = model.model.decoder
    seen: dict[str, torch.Tensor] = {}

    def keep(name: Any) -> Callable[..., None]:
        def hook(_module: Any, _args: Any, output: Any) -> None:
            seen[name] = (output[0] if isinstance(output, tuple) else output)[0]

        return hook

    handles = [
        layer.register_forward_hook(keep(f'enc_layer{k}_out')) for k, layer in enumerate(enc.layers)
    ]
    handles += [
        layer.register_forward_hook(keep(f'dec_layer{k}_out'))
        for k, layer in enumerate(dec_model.layers)
    ]
    try:
        x = features[None]
        c1 = F.gelu(enc.conv1(x))
        c2 = F.gelu(enc.conv2(c1))
        res = enc(x, output_hidden_states=True)
        dec = dec_model(
            input_ids=torch.tensor([tokens]),
            encoder_hidden_states=res.last_hidden_state,
            output_hidden_states=True,
            output_attentions=True,
        )
    finally:
        for handle in handles:
            handle.remove()
    out = {
        'conv1': c1[0].T,
        'conv2': c2[0].T,
        'enc_in': res.hidden_states[0][0],
        'enc_out': res.last_hidden_state[0],
        'dec_embed': dec.hidden_states[0][0],
        'dec_out': dec.last_hidden_state[0],
        'logits': model.proj_out(dec.last_hidden_state)[0],
        **seen,
    }
    for k, att in enumerate(dec.cross_attentions):
        out[f'dec_cross_attn{k}'] = att[0]
    return {k: v.detach().float().contiguous() for k, v in out.items()}


def token_timestamps(model: Any, features: Any, valid: int) -> dict:
    """`generate(return_token_timestamps=True)` for one input: its token ids and timestamps."""
    import torch

    try:
        res = model.generate(
            features[None],
            language='en',
            task='transcribe',
            return_timestamps=False,
            return_token_timestamps=True,
            return_dict_in_generate=True,
            num_frames=valid,
            do_sample=False,
            num_beams=1,
            max_new_tokens=MAX_NEW_TOKENS,
        )
    except (ValueError, KeyError, TypeError, IndexError, RuntimeError) as exc:
        return {
            'error': f'{type(exc).__name__}: {exc}'
        }  # recorded so a changed API shows in the fixture
    return {
        'ids': [int(t) for t in res['sequences'][0].tolist()],
        'seconds': [
            round(float(v), 6) for v in torch.as_tensor(res['token_timestamps'])[0].tolist()
        ],
    }


def main() -> None:
    """Run the synthetic model through transformers and write the oracle outputs under ``--out``."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('--model', type=Path, required=True, help='gen_synth_model.py output directory')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--threads', type=int, default=4, help='torch CPU threads (the host is shared)')
    args = ap.parse_args()
    refuse_forbidden_gpu()

    import torch
    from safetensors.torch import save_file
    from transformers import WhisperForConditionalGeneration

    torch.set_num_threads(args.threads)
    model = WhisperForConditionalGeneration.from_pretrained(
        args.model, dtype=torch.float32, attn_implementation='eager'
    ).eval()
    cfg = model.generation_config
    prompt = [
        cfg.decoder_start_token_id,
        cfg.lang_to_id['<|en|>'],
        cfg.task_to_id['transcribe'],
        cfg.no_timestamps_token_id,
    ]
    feats = torch.from_numpy(synth_features())

    sequences, tensors = [], {}
    with torch.no_grad():
        for i in range(feats.shape[0]):
            enc = model.model.encoder(feats[i : i + 1]).last_hidden_state
            tokens, margin = greedy(
                model,
                enc,
                prompt,
                list(cfg.suppress_tokens),
                list(cfg.begin_suppress_tokens),
                cfg.eos_token_id,
            )
            if i in ENCODER_ONLY_INPUTS:
                tensors[f'enc_out_input{i}'] = enc[0].contiguous()
            if i == FULL_INPUT:
                acts = stage_activations(model, feats[i], (prompt + tokens)[:-1])
                tensors.update({f'input{i}.{k}': v for k, v in acts.items()})
            sequences.append(
                {
                    'input': i,
                    'valid_frames': SYNTH_VALID_FRAMES[i],
                    'prompt': prompt,
                    'tokens': tokens,
                    'min_margin': round(margin, 6),
                    'token_timestamps': token_timestamps(model, feats[i], SYNTH_VALID_FRAMES[i]),
                }
            )
    args.out.mkdir(parents=True, exist_ok=True)
    save_file(
        {
            'features': feats.half().contiguous(),
            'valid_frames': torch.tensor(SYNTH_VALID_FRAMES, dtype=torch.int32),
        },
        str(args.out / 'inputs.safetensors'),
    )
    save_file(
        {k: v.contiguous() for k, v in tensors.items()}, str(args.out / 'activations.safetensors')
    )
    import transformers

    dump_json(
        args.out / 'greedy.json',
        {
            'oracle': 'O-synth-T',
            'transformers': transformers.__version__,
            'torch': torch.__version__.split('+')[0],
            'alignment_heads': [list(h) for h in cfg.alignment_heads],
            'sequences': sequences,
        },
    )
    write_manifest(args.out)
    print(f'{len(sequences)} inputs, {len(tensors)} tensors -> {args.out}')


if __name__ == '__main__':
    os.environ.setdefault('TOKENIZERS_PARALLELISM', 'false')
    main()
