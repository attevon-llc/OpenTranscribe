#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "numpy==2.4.6",
#   "tokenizers==0.22.2",
#   "torch==2.11.0",
#   "transformers==5.10.4",
# ]
# ///
"""Seeded synthetic Whisper for the CPU oracles of the native runtime (WN plan section 3.1).

    uv run scripts/bench/wn_oracle/gen_synth_model.py --out DIR [--seed 1234] [--init-std 0.4]

Random weights, d_model 128, two heads, two encoder and two decoder layers, 80 mel bins, 1,500
source positions and a 2,048-entry vocabulary laid out like Whisper's (text ids, end of text,
start of transcript, four languages, translate and transcribe, three markers, no-timestamps and
1,501 timestamp tokens). Writes ``model.safetensors`` (FP32), ``config.json``,
``generation_config.json`` (two alignment heads), ``tokenizer.json`` (a byte-level BPE trained on
a seeded corpus, then the special tokens in layout order) and ``MANIFEST.sha256``. The model is
about 6 MB; it exists so a host reference can be checked against ``transformers`` and
CTranslate2 on a CPU in seconds.

No GPU is used. torch and transformers import lazily so ``--help`` works anywhere.
"""

from __future__ import annotations

import argparse
import os
import random
from pathlib import Path

from wn_common import SYNTH_LANGUAGES, SYNTH_N_MELS, SYNTH_VOCAB, synth_layout, write_manifest


class SeededRandom(random.Random):
    """Seeded generator for reproducible fixtures; never used for secrets."""


D_MODEL = 128
HEADS = 2
LAYERS = 2
FFN = 512
SOURCE_POSITIONS = 1500
TARGET_POSITIONS = 448
ALIGNMENT_HEADS = [[1, 0], [1, 1]]  # (decoder layer, head): the last layer, like the real tables


def corpus(seed: int, lines: int = 4000) -> list[str]:
    """A seeded corpus of invented words, so the BPE trainer sees stable statistics."""
    rng = SeededRandom(seed)
    syllables = [a + b for a in 'bdfgklmnprstvz' for b in 'aeiou'] + ['th', 'sh', 'ing', 'er', 'on']
    words = [''.join(rng.choice(syllables) for _ in range(rng.randint(1, 4))) for _ in range(900)]
    return [
        ' '.join(rng.choice(words) for _ in range(rng.randint(3, 12))) + '.' for _ in range(lines)
    ]


def build_tokenizer(layout: dict, seed: int, path: Path) -> None:
    """Train a small byte-level BPE tokenizer for the synthetic model and save it to ``path``."""
    from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers

    tok = Tokenizer(models.BPE())
    tok.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tok.decoder = decoders.ByteLevel()
    trainer = trainers.BpeTrainer(
        vocab_size=layout['text_vocab'],
        initial_alphabet=pre_tokenizers.ByteLevel.alphabet(),
        special_tokens=[],
        show_progress=False,
    )
    tok.train_from_iterator(corpus(seed), trainer)
    if tok.get_vocab_size() != layout['text_vocab']:
        raise SystemExit(
            f'BPE reached {tok.get_vocab_size()} of {layout["text_vocab"]} text tokens'
        )
    stamps = [f'<|{i * 0.02:.2f}|>' for i in range(1501)]
    tok.add_special_tokens([*layout['special_tokens'], *stamps])
    if tok.get_vocab_size() != SYNTH_VOCAB:
        raise SystemExit(f'vocabulary has {tok.get_vocab_size()} entries, expected {SYNTH_VOCAB}')
    for name, idx in layout['ids'].items():
        if tok.token_to_id(name) != idx:
            raise SystemExit(f'{name} has id {tok.token_to_id(name)}, layout says {idx}')
    tok.save(str(path))
    path.write_text(
        path.read_text() + '\n'
    )  # end-of-file-fixer would add it and break the manifest


def suppress_lists(layout: dict, seed: int) -> tuple[list[int], list[int]]:
    """Ten seeded text ids to suppress everywhere; a space-like id and end of text at the start."""
    rng = SeededRandom(seed + 1)
    suppress = sorted(rng.sample(range(layout['text_vocab']), 10))
    begin = sorted({rng.randrange(layout['text_vocab']), layout['eot']})
    return suppress, begin


def eot_row(model, layout: dict, seed: int):
    """An end-of-text embedding that wins on about one step in fifteen.

    A random embedding row is as likely to be anti-correlated with the decoder's output as not, so
    sequences would never end and beam search would never finish a hypothesis. The row points along
    the mean final hidden state of seeded teacher-forced passes, scaled so its logit reaches the
    median best text logit at the 93rd percentile of the projections.
    """
    import torch
    from wn_common import synth_features

    emb = model.model.decoder.embed_tokens.weight
    gen = torch.Generator().manual_seed(seed + 2)
    ids = torch.randint(0, layout['text_vocab'], (6, 24), generator=gen)
    enc = model.model.encoder(torch.from_numpy(synth_features(seed)[:1])).last_hidden_state
    hidden = model.model.decoder(
        input_ids=ids, encoder_hidden_states=enc.expand(6, -1, -1)
    ).last_hidden_state
    hidden = hidden.reshape(-1, hidden.shape[-1])
    best_text = (hidden @ emb[: layout['text_vocab']].T).max(dim=1).values
    direction = hidden.mean(dim=0)
    direction = direction / direction.norm()
    proj = hidden @ direction
    return direction * (best_text.median() / torch.quantile(proj, 0.93))


def build_model(layout: dict, seed: int, init_std: float, timestamp_scale: float):
    """Build the seeded, randomly initialised tiny Whisper model for ``layout``."""
    import torch
    from transformers import GenerationConfig, WhisperConfig, WhisperForConditionalGeneration

    suppress, begin = suppress_lists(layout, seed)
    config = WhisperConfig(
        vocab_size=SYNTH_VOCAB,
        num_mel_bins=SYNTH_N_MELS,
        d_model=D_MODEL,
        encoder_layers=LAYERS,
        decoder_layers=LAYERS,
        encoder_attention_heads=HEADS,
        decoder_attention_heads=HEADS,
        encoder_ffn_dim=FFN,
        decoder_ffn_dim=FFN,
        max_source_positions=SOURCE_POSITIONS,
        max_target_positions=TARGET_POSITIONS,
        init_std=init_std,
        pad_token_id=layout['eot'],
        bos_token_id=layout['eot'],
        eos_token_id=layout['eot'],
        decoder_start_token_id=layout['sot'],
        suppress_tokens=suppress,
        begin_suppress_tokens=begin,
        activation_function='gelu',
    )
    torch.manual_seed(seed)
    model = WhisperForConditionalGeneration(config).eval()
    with torch.no_grad():
        # The embedding is tied to the output layer. Quieter timestamp rows keep greedy text-only
        # (a random model would otherwise pick among 1,501 timestamps).
        emb = model.model.decoder.embed_tokens.weight
        emb[layout['timestamp_begin'] :] *= timestamp_scale
        emb[layout['eot']] = eot_row(model, layout, seed)
    model.generation_config = GenerationConfig(
        alignment_heads=ALIGNMENT_HEADS,
        begin_suppress_tokens=begin,
        suppress_tokens=suppress,
        decoder_start_token_id=layout['sot'],
        eos_token_id=layout['eot'],
        pad_token_id=layout['eot'],
        bos_token_id=layout['eot'],
        is_multilingual=True,
        lang_to_id={f'<|{lang}|>': layout['languages'][lang] for lang in SYNTH_LANGUAGES},
        task_to_id={'translate': layout['translate'], 'transcribe': layout['transcribe']},
        no_timestamps_token_id=layout['no_timestamps'],
        prev_sot_token_id=layout['sot_prev'],
        max_initial_timestamp_index=50,
        max_length=TARGET_POSITIONS,
        return_timestamps=False,
    )
    return model


def main() -> None:
    """Write the synthetic Whisper model and tokenizer under ``--out``."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('--out', type=Path, required=True, help='directory to write the model into')
    ap.add_argument('--seed', type=int, default=1234)
    ap.add_argument(
        '--init-std',
        type=float,
        default=0.4,
        help='weight scale; large enough that logit margins are far above FP32 rounding',
    )
    ap.add_argument('--timestamp-scale', type=float, default=0.3)
    args = ap.parse_args()
    layout = synth_layout()
    args.out.mkdir(parents=True, exist_ok=True)
    model = build_model(layout, args.seed, args.init_std, args.timestamp_scale)
    model.save_pretrained(args.out, safe_serialization=True)
    build_tokenizer(layout, args.seed, args.out / 'tokenizer.json')
    write_manifest(args.out)
    n = sum(p.numel() for p in model.parameters())
    print(f'{n} parameters -> {args.out}')


if __name__ == '__main__':
    # The committed fixtures were made with four OpenMP threads, and the end-of-text row (a
    # quantile over a matmul) changes bits with the count; torch reads it at import.
    os.environ.setdefault('OMP_NUM_THREADS', '4')
    main()
