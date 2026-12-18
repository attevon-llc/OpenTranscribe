#!/usr/bin/env python3
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "ctranslate2==4.8.4",
#   "numpy==2.4.6",
#   "torch==2.11.0",
#   "transformers==5.10.4",
# ]
# ///
r"""Record CTranslate2's Whisper search on CPU, for ot-whisper's search reference (LN-C3).

The fixture lets ``engine/crates/ot-whisper/tests/ct2_search.rs`` replay CTranslate2 4.8.4 (the
v0.7.0 baseline's engine) through the Rust reference, without a GPU and without a model.

How: a tiny Whisper is built whose decoder logits depend only on the LAST input token. The
decoder position embeddings and the output projections of self-attention, cross-attention and
the MLP are zero, so the hidden state of a step is the token embedding alone; the encoder then
cannot reach the logits either. Its next-token logits are therefore a ``vocab x vocab`` table,
read back from CTranslate2 itself (``return_logits_vocab`` behind a forced two-token prefix), so
the replay uses CTranslate2's own float32 values. CTranslate2's ``generate`` is then run over a
grid of options (beam 1/2/5/8, patience, length and repetition penalties, n-gram ban, suppressed
tokens, blank suppression, timestamp mode, max initial timestamp, step limits, previous-text and
hotword prompts, sampling) and every result is recorded.

CPU only (``CUDA_VISIBLE_DEVICES`` is cleared before torch loads); no network; about 10 s.

    backend/venv/bin/python -I scripts/bench/wn_oracle/search_semantics_ct2.py \
        --out engine/crates/ot-whisper/tests/fixtures/ct2_search.json

Exit 0 on success, 2 on bad arguments.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import struct
import tempfile
from pathlib import Path
from typing import Any

N_TEXT = 24
LANGS = ['<|en|>', '<|de|>']
SPECIALS = [
    '<|endoftext|>',
    '<|startoftranscript|>',
    *LANGS,
    '<|translate|>',
    '<|transcribe|>',
    '<|startoflm|>',
    '<|startofprev|>',
    '<|nospeech|>',
    '<|notimestamps|>',
]
N_TIMESTAMPS = 60
TOKENS = (
    [f't{i}' for i in range(N_TEXT)]
    + SPECIALS
    + [f'<|{i * 0.02:.2f}|>' for i in range(N_TIMESTAMPS)]
)
VOCAB = len(TOKENS)
EOT, SOT, EN, DE, TRANSLATE, TRANSCRIBE, SOT_LM, SOT_PREV, NO_SPEECH, NO_TIMESTAMPS = (
    TOKENS.index(t) for t in SPECIALS
)
SUPPRESS_IDS = [1, 9, TRANSLATE, TRANSCRIBE, SOT, SOT_PREV, SOT_LM, NO_SPEECH]
SUPPRESS_IDS_BEGIN = [2, EOT]
# Text tokens whose embedding points at <|endoftext|>: decoding ends after them, so hypotheses
# of many lengths finish at different steps.
ENDERS = [4, 11, 17, 22]
MODELS = {'peaked': (11, 1.6), 'flat': (23, 0.45)}


def build_model(seed: int, scale: float, out_dir: Path) -> Any:
    """Converts the last-token Whisper with CTranslate2's own Whisper loader and loads it."""
    import ctranslate2
    import torch
    from ctranslate2.converters.transformers import WhisperLoader
    from transformers import WhisperConfig, WhisperForConditionalGeneration

    torch.manual_seed(seed)
    config = WhisperConfig(
        vocab_size=VOCAB,
        num_mel_bins=4,
        encoder_layers=1,
        encoder_attention_heads=2,
        decoder_layers=1,
        decoder_attention_heads=2,
        d_model=16,
        encoder_ffn_dim=32,
        decoder_ffn_dim=32,
        max_source_positions=4,
        max_target_positions=448,
        tie_word_embeddings=False,
        eos_token_id=EOT,
        bos_token_id=SOT,
        decoder_start_token_id=SOT,
        pad_token_id=EOT,
    )
    model = WhisperForConditionalGeneration(config).eval()
    with torch.no_grad():
        decoder = model.model.decoder
        decoder.embed_positions.weight.zero_()
        for layer in decoder.layers:
            for module in (layer.self_attn.out_proj, layer.encoder_attn.out_proj, layer.fc2):
                module.weight.zero_()
                module.bias.zero_()
        model.proj_out.weight.normal_(0.0, scale)
        for token in ENDERS:
            decoder.embed_tokens.weight[token] = 3.0 * model.proj_out.weight[
                EOT
            ] + 0.3 * torch.randn(16)
    spec = WhisperLoader().get_model_spec(model)
    spec.config.suppress_ids = SUPPRESS_IDS
    spec.config.suppress_ids_begin = SUPPRESS_IDS_BEGIN
    spec.config.lang_ids = [EN, DE]
    spec.config.alignment_heads = [(0, 0)]
    spec.register_vocabulary(TOKENS)
    spec.validate()
    spec.optimize(quantization=None)
    out_dir.mkdir(parents=True)
    spec.save(str(out_dir))
    return ctranslate2.models.Whisper(str(out_dir), device='cpu', compute_type='float32')


def features(batch: int) -> Any:
    """Return an all-zero encoder output of the given batch size as a CTranslate2 storage view."""
    import ctranslate2
    import numpy as np

    return ctranslate2.StorageView.from_array(np.zeros((batch, 4, 8), dtype=np.float32))


def logits_table(whisper: Any) -> list[str]:
    """Row X = CTranslate2's raw next-token logits after input X, as little-endian f32 hex."""
    import numpy as np

    prompts = [[SOT, NO_TIMESTAMPS, 0, x] for x in range(VOCAB)]
    results = whisper.generate(
        features(VOCAB),
        prompts,
        beam_size=1,
        max_length=8,
        suppress_tokens=[],
        suppress_blank=False,
        return_logits_vocab=True,
    )
    rows = []
    for result in results:
        row = np.asarray(result.logits[0][2], dtype=np.float32)
        rows.append(b''.join(struct.pack('<f', float(v)) for v in row).hex())
    return rows


PROMPTS = {
    'plain': [SOT, EN, TRANSCRIBE, NO_TIMESTAMPS],
    'timestamps': [SOT, EN, TRANSCRIBE],
    'hotwords': [SOT_PREV, 3, 7, 11, SOT, EN, TRANSCRIBE, NO_TIMESTAMPS],
    'hotwords_ts': [SOT_PREV, 3, 7, SOT, DE, TRANSLATE],
    'sot_only': [SOT],
    'previous_then_sot': [SOT_PREV, 5, 13, SOT],
}


def option_grid() -> list[dict[str, Any]]:
    """The deterministic option sets: a base grid plus one-factor variations."""
    grid: list[dict[str, Any]] = []
    for beam, prompt, penalty in itertools.product([1, 2, 5, 8], PROMPTS, [1.0, 0.0, 0.6]):
        grid.append({'prompt': prompt, 'beam_size': beam, 'length_penalty': penalty})
    variations: list[dict[str, Any]] = [
        {'repetition_penalty': 1.25},
        {'repetition_penalty': 0.8},
        {'repetition_penalty': 1.6, 'length_penalty': 0.0},
        {'no_repeat_ngram_size': 1},
        {'no_repeat_ngram_size': 2},
        {'no_repeat_ngram_size': 3},
        {'suppress_blank': False},
        {'suppress_tokens': []},
        {'suppress_tokens': [0, 3, 5, 8, 30]},
        {'suppress_tokens': [-1, 6, 7]},
        {'patience': 2.0},
        {'patience': 1.5},
        {'patience': 0.5},
        {'max_initial_timestamp_index': 0},
        {'max_initial_timestamp_index': 3},
        {'max_length': 12},
        {'max_length': 448, 'length_penalty': 0.0, 'repetition_penalty': 1.1},
    ]
    for variation, beam, prompt in itertools.product(
        variations, [1, 5, 8], ['timestamps', 'hotwords']
    ):
        grid.append({'prompt': prompt, 'beam_size': beam, **variation})
    for beam in [2, 5]:
        grid.append({'prompt': 'plain', 'beam_size': beam, 'num_hypotheses': beam})
    return grid


def run_case(whisper: Any, case: dict[str, Any]) -> dict[str, Any]:
    """Generate with one search-settings case and record the hypotheses and scores."""
    prompt = PROMPTS[case['prompt']]
    kwargs = {k: v for k, v in case.items() if k != 'prompt'}
    kwargs.setdefault('max_length', len(prompt) + 40 if case['prompt'] == 'hotwords' else 448)
    result = whisper.generate(
        features(1),
        [prompt],
        return_scores=True,
        return_no_speech_prob=True,
        **kwargs,
    )[0]
    return {
        'prompt': prompt,
        'options': kwargs,
        'sequences': [list(map(int, s)) for s in result.sequences_ids],
        'scores': [float(s) for s in result.scores],
        'no_speech_prob': float(result.no_speech_prob),
    }


def sampled_cases(whisper: Any) -> list[dict[str, Any]]:
    """Run the sampled cases.

    CTranslate2's draws cannot be reproduced, so only the score semantics are checked
    (scores are untempered log probabilities of the drawn tokens).
    """
    import ctranslate2

    ctranslate2.set_random_seed(1234)
    cases = []
    for prompt, temperature, best_of in itertools.product(
        ['timestamps', 'plain'], [0.4, 1.0, 1.7], [1, 3]
    ):
        cases.append(
            run_case(
                whisper,
                {
                    'prompt': prompt,
                    'beam_size': 1,
                    'sampling_topk': 0,
                    'sampling_temperature': temperature,
                    'num_hypotheses': best_of,
                    'repetition_penalty': 1.2,
                },
            )
        )
    return cases


def main() -> int:
    """Write the CTranslate2 search-semantics fixture JSON and return the exit status."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument('--out', type=Path, required=True, help='fixture JSON to write')
    args = parser.parse_args()
    os.environ['CUDA_VISIBLE_DEVICES'] = ''
    import ctranslate2

    fixture: dict[str, Any] = {
        'generator': 'scripts/bench/wn_oracle/search_semantics_ct2.py',
        'ctranslate2': ctranslate2.__version__,
        'compute_type': 'float32',
        'device': 'cpu',
        'special': {
            'eot': EOT,
            'sot': SOT,
            'no_speech': NO_SPEECH,
            'no_timestamps': NO_TIMESTAMPS,
            'vocab_size': VOCAB,
        },
        'suppress_ids': SUPPRESS_IDS,
        'suppress_ids_begin': SUPPRESS_IDS_BEGIN,
        'models': {},
    }
    with tempfile.TemporaryDirectory() as scratch:
        for name, (seed, scale) in MODELS.items():
            whisper = build_model(seed, scale, Path(scratch) / name)
            fixture['models'][name] = {
                'seed': seed,
                'scale': scale,
                'logits': logits_table(whisper),
                'cases': [run_case(whisper, case) for case in option_grid()],
                'sampled': sampled_cases(whisper),
            }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(fixture, indent=0, sort_keys=True) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
