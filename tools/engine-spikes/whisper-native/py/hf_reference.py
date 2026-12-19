#!/usr/bin/env python3
"""The `transformers` oracle for `whisper-native parity` (survey §8 token parity), GPU, M0-N only.

    CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 scripts/bench/run-in-v070.sh -I hf_reference.py \
        --snapshot HF_SNAPSHOT_DIR --manifest EXPORTED_DIR/manifest.json \
        --windows WINDOWS_DIR --count 20 --language en --out REF_DIR

Follows mimizuku's scripts/hf_reference.py (0a0aced): per-stage values from `transformers` on the
same input, so the engine can be diffed stage by stage. Differences: the input is the windows
faster-whisper's batched pipeline decodes (py/fw_windows.py dump), features are faster-whisper's
FeatureExtractor's for each window (as the batched pipeline computes them, not transformers'
30 s padding), and greedy decoding is a plain loop with the exported manifest's prompt,
suppressed tokens and blank suppression, so both engines apply identical rules; FP16 weights,
`argmax` ties to the lowest id.

Writes REF_DIR/reference.safetensors (`features` [n, n_mels, 3000] f32; `encoder.<k>` [1500, d]
f32 for the first --encoder-windows) and REF_DIR/reference.json (language, window indices,
token sequences with prompt and eos), and links REF_DIR/windows to WINDOWS_DIR.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import torch
from faster_whisper.audio import pad_or_trim
from faster_whisper.feature_extractor import FeatureExtractor
from safetensors.numpy import save_file
from transformers import WhisperForConditionalGeneration


def window_audio(audio: np.ndarray, ranges: list[list[int]]) -> np.ndarray:
    return np.concatenate([audio[a:b] for a, b in ranges]).astype(np.float32)


def greedy(
    model,
    enc: torch.Tensor,
    prompt: list[int],
    suppress: list[int],
    begin: list[int],
    eos: int,
    max_len: int,
) -> list[int]:
    ids = torch.tensor([prompt], device=enc.device)
    past, out = None, list(prompt)
    for step in range(max_len - len(prompt)):
        o = model(
            encoder_outputs=(enc,), decoder_input_ids=ids, past_key_values=past, use_cache=True
        )
        past = o.past_key_values
        logits = o.logits[0, -1].float()
        logits[suppress] = -float('inf')
        if step == 0:
            logits[begin] = -float('inf')
        t = int(torch.argmax(logits))
        out.append(t)
        if t == eos:
            break
        ids = torch.tensor([[t]], device=enc.device)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        '--snapshot', type=Path, required=True, help='HF snapshot of the exported model'
    )
    ap.add_argument('--manifest', type=Path, required=True, help='manifest.json of the export')
    ap.add_argument('--windows', type=Path, required=True, help='py/fw_windows.py dump directory')
    ap.add_argument('--count', type=int, default=20)
    ap.add_argument('--encoder-windows', type=int, default=3)
    ap.add_argument('--language', default='en')
    ap.add_argument('--out', type=Path, required=True)
    a = ap.parse_args()

    m = json.loads(a.manifest.read_text())
    doc = json.loads((a.windows / 'windows.json').read_text())
    audio = np.fromfile(a.windows / 'audio.f32', dtype='<f4')
    total = len(doc['windows'])
    picks = sorted({round(i * (total - 1) / max(1, a.count - 1)) for i in range(a.count)})
    fe = FeatureExtractor(feature_size=m['dims']['n_mels'])
    feats = np.stack(
        [pad_or_trim(fe(window_audio(audio, doc['windows'][i]['ranges']))[..., :-1]) for i in picks]
    ).astype(np.float32)

    model = (
        WhisperForConditionalGeneration.from_pretrained(
            a.snapshot, dtype=torch.float16, use_safetensors=True
        )
        .to('cuda')
        .eval()
    )
    tok = m['tokens']
    lang = dict(tok['languages'])[a.language]
    prompt = [tok['sot'], lang, tok['transcribe'], tok['no_timestamps']]
    tensors = {'features': feats}
    sequences = []
    with torch.no_grad():
        for k in range(len(picks)):
            x = torch.from_numpy(feats[k : k + 1]).to('cuda', torch.float16)
            enc = model.model.encoder(x).last_hidden_state
            if k < a.encoder_windows:
                tensors[f'encoder.{k}'] = enc[0].float().cpu().numpy()
            sequences.append(
                greedy(
                    model,
                    enc,
                    prompt,
                    m['suppress_tokens'],
                    m['begin_suppress_tokens'],
                    tok['eot'],
                    m['dims']['max_target_positions'],
                )
            )
    a.out.mkdir(parents=True, exist_ok=True)
    save_file(tensors, str(a.out / 'reference.safetensors'))
    (a.out / 'reference.json').write_text(
        json.dumps(
            {
                'language': a.language,
                'windows': picks,
                'tokens': sequences,
                'encoder_windows': min(a.encoder_windows, len(picks)),
                'snapshot': str(a.snapshot),
                'torch': torch.__version__,
            }
        )
        + '\n'
    )
    link = a.out / 'windows'
    if not link.exists():
        link.symlink_to(a.windows.resolve())
    print(f'{len(picks)} windows -> {a.out}')


if __name__ == '__main__':
    main()
