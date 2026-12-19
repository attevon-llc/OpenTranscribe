#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "av==18.1.1",
#   "faster-whisper==1.2.1",
#   "numpy==2.4.6",
#   "safetensors==0.8.0",
#   "torch==2.11.0",
#   "transformers==5.10.4",
# ]
# ///
r"""O-real-T: `transformers` on a real Whisper checkpoint, per oracle window (WN plan 3.1). GPU leg.

    CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 uv run scripts/bench/wn_oracle/oracle_real_transformers.py \
        --snapshot HF_SNAPSHOT_DIR --manifest docs/results/benchmark-corpus/wn_oracle_windows.json \
        --set O20 --dumps DUMPS_DIR --language en --out OUT_DIR

``DUMPS_DIR/<source>/{audio.f32,windows.json}`` come from ``oracle_real_faster_whisper.py dump``;
the script refuses a dump whose windows differ from the manifest's. For every window of the set it
writes, into ``reference.safetensors``:

- ``features_fw.<n>``: faster-whisper's features (computed on the un-padded window, last frame
  dropped, then padded with zeros to 3,000 frames: the pipeline's mode), and
- ``features_hf.<n>``: `transformers`' features (the audio padded to 30 s first), the mode the
  device log-mel's oracle needs;

and for the first ``--encoder-windows`` windows ``encoder_in.<n>.<layer>`` (the input of every
encoder layer, FP16) and ``encoder_out.<n>``. ``reference.json`` has per window the greedy tokens
with CTranslate2's rules (suppress list, blank suppression at the first position, ``<|notimestamps|>``
prompt, at most 224 new tokens), the smallest logit margin, and ``generate(return_token_timestamps)``
ids and times (or its error). The model runs on the faster-whisper features. Refuses GPU 0.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
from typing import Any

from wn_common import dump_json, refuse_forbidden_gpu, require_gpu_selection, write_manifest
from wn_windows import SR, window_audio

MAX_NEW_TOKENS = 224  # CTranslate2 decodes at most max_length / 2 tokens (whisper.cc)
N_FRAMES = 3000


def greedy(
    model: Any, enc: Any, prompt: Any, suppress: Any, begin: Any, eot: Any, device: Any
) -> tuple[list[int], float]:
    """Greedy decode with a KV cache; returns ``(tokens, smallest logit margin)``."""
    import torch

    ids = torch.tensor([prompt], device=device)
    past, out, margin = None, [], float('inf')
    for step in range(MAX_NEW_TOKENS):
        res = model(
            encoder_outputs=(enc,), decoder_input_ids=ids, past_key_values=past, use_cache=True
        )
        past = res.past_key_values
        logits = res.logits[0, -1].float()
        logits[suppress] = float('-inf')
        if step == 0:
            logits[begin] = float('-inf')
        top = torch.topk(logits, 2)
        margin = min(margin, float(top.values[0] - top.values[1]))
        token = int(top.indices[0])
        out.append(token)
        if token == eot:
            break
        ids = torch.tensor([[token]], device=device)
    return out, margin


def generate_timestamps(
    model: Any, features: Any, num_frames: int, language: str
) -> dict[str, Any]:
    """Token ids and seconds from `generate(return_token_timestamps=True)`, or its error text."""
    import torch

    try:
        res = model.generate(
            features,
            language=language,
            task='transcribe',
            return_timestamps=False,
            return_token_timestamps=True,
            return_dict_in_generate=True,
            num_frames=num_frames,
            do_sample=False,
            num_beams=1,
            max_new_tokens=MAX_NEW_TOKENS,
        )
    except (ValueError, KeyError, TypeError, IndexError, RuntimeError) as exc:
        return {'error': f'{type(exc).__name__}: {exc}'}
    return {
        'ids': [int(t) for t in res['sequences'][0].tolist()],
        'seconds': [
            round(float(v), 6) for v in torch.as_tensor(res['token_timestamps'])[0].tolist()
        ],
    }


def main() -> None:
    """Run the real Hugging Face Whisper snapshot on the oracle inputs and write its outputs."""
    import json

    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        '--snapshot',
        type=Path,
        required=True,
        help='HF snapshot directory (safetensors, config, generation_config)',
    )
    ap.add_argument('--manifest', type=Path, required=True)
    ap.add_argument('--set', dest='set_name', choices=['O20', 'O200'], required=True)
    ap.add_argument('--dumps', type=Path, required=True)
    ap.add_argument('--language', default='en')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--encoder-windows', type=int, default=3)
    ap.add_argument('--device', choices=['cuda', 'cpu'], default='cuda')
    ap.add_argument('--dtype', choices=['float16', 'float32'], default='float16')
    ap.add_argument(
        '--attn', default='sdpa', help='attention implementation (transformers default)'
    )
    ap.add_argument('--limit', type=int, help='first N windows only (smoke runs)')
    args = ap.parse_args()
    if args.device == 'cuda':
        require_gpu_selection()
    else:
        refuse_forbidden_gpu()

    import numpy as np
    import torch
    import transformers
    from faster_whisper.audio import pad_or_trim
    from faster_whisper.feature_extractor import FeatureExtractor
    from safetensors.torch import save_file
    from transformers import WhisperFeatureExtractor, WhisperForConditionalGeneration

    manifest = json.loads(args.manifest.read_text())
    entries = manifest['sets'][args.set_name][: args.limit]
    dtype = getattr(torch, args.dtype)
    model = (
        WhisperForConditionalGeneration.from_pretrained(
            args.snapshot, dtype=dtype, attn_implementation=args.attn
        )
        .to(args.device)
        .eval()
    )
    cfg = model.generation_config
    n_mels = model.config.num_mel_bins
    prompt = [
        cfg.decoder_start_token_id,
        cfg.lang_to_id[f'<|{args.language}|>'],
        cfg.task_to_id['transcribe'],
        cfg.no_timestamps_token_id,
    ]
    fw_extractor = FeatureExtractor(feature_size=n_mels)
    hf_extractor = WhisperFeatureExtractor(feature_size=n_mels)

    audio_cache: dict[str, np.ndarray] = {}
    tensors: dict[str, torch.Tensor] = {}
    windows = []
    with torch.no_grad():
        for n, item in enumerate(entries):
            source = item['source']
            if source not in audio_cache:
                audio_cache[source] = np.memmap(
                    args.dumps / source / 'audio.f32', dtype='<f4', mode='r'
                )
                dumped = json.loads((args.dumps / source / 'windows.json').read_text())['windows']
                if (
                    item['window'] is not None
                    and dumped[item['window']]['ranges'] != item['ranges']
                ):
                    raise SystemExit(
                        f'{source}: the dumped windows differ from the manifest; rebuild the dump'
                    )
            audio = window_audio(audio_cache[source], item['ranges'])
            num_frames = math.ceil(audio.shape[0] / SR) * 100
            fw = pad_or_trim(fw_extractor(audio)[..., :-1], N_FRAMES).astype(np.float32)
            hf = (
                hf_extractor(audio, sampling_rate=SR, return_tensors='np')
                .input_features[0]
                .astype(np.float32)
            )
            tensors[f'features_fw.{n}'] = torch.from_numpy(fw)
            tensors[f'features_hf.{n}'] = torch.from_numpy(hf)
            x = torch.from_numpy(fw)[None].to(args.device, dtype)
            res = model.model.encoder(x, output_hidden_states=n < args.encoder_windows)
            if n < args.encoder_windows:
                for layer, hidden in enumerate(res.hidden_states[:-1]):
                    tensors[f'encoder_in.{n}.{layer}'] = hidden[0].half().cpu()
                tensors[f'encoder_out.{n}'] = res.last_hidden_state[0].half().cpu()
            tokens, margin = greedy(
                model,
                res.last_hidden_state,
                prompt,
                list(cfg.suppress_tokens),
                list(cfg.begin_suppress_tokens),
                cfg.eos_token_id,
                args.device,
            )
            stamps = generate_timestamps(model, x, num_frames, args.language)
            windows.append(
                {
                    'n': n,
                    'source': source,
                    'window': item['window'],
                    'samples': int(audio.shape[0]),
                    'num_frames': num_frames,
                    'tokens': tokens,
                    'min_margin': round(margin, 6),
                    'token_timestamps': stamps,
                    'generate_tokens_equal': stamps.get('ids', [])[len(prompt) :] == tokens
                    if 'ids' in stamps
                    else None,
                }
            )
    args.out.mkdir(parents=True, exist_ok=True)
    save_file(
        {k: v.contiguous() for k, v in tensors.items()}, str(args.out / 'reference.safetensors')
    )
    dump_json(
        args.out / 'reference.json',
        {
            'oracle': 'O-real-T',
            'set': args.set_name,
            'snapshot': args.snapshot.name,
            'language': args.language,
            'dtype': args.dtype,
            'device': args.device,
            'attn': args.attn,
            'prompt': prompt,
            'transformers': transformers.__version__,
            'torch': torch.__version__.split('+')[0],
            'encoder_windows': min(args.encoder_windows, len(entries)),
            'windows': windows,
        },
    )
    write_manifest(args.out)
    print(f'{len(windows)} windows -> {args.out}')


if __name__ == '__main__':
    main()
