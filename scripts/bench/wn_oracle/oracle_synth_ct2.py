#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "ctranslate2==4.8.4",
#   "numpy==2.4.6",
#   "tokenizers==0.22.2",
#   "torch==2.11.0",
#   "transformers==5.10.4",
# ]
# ///
"""O-synth-C: CTranslate2 4.8.4 FP32 on the synthetic Whisper (WN plan section 3.1), CPU only.

    uv run scripts/bench/wn_oracle/oracle_synth_ct2.py --model DIR --out DIR [--work DIR]

Converts the model of ``gen_synth_model.py`` with CTranslate2's own converter (FP32, no
quantisation), then records for the eight synthetic inputs of ``wn_common.synth_features``:

- ``cases.json``: ``generate`` for every option set of ``OPTION_SETS`` (greedy; beam 2, 5 and 8 at
  patience 1 and 2; length penalties; repetition penalty; hotword prompts; timestamp mode; other
  language and task; short ``max_length``): 25 sets by 8 inputs = 200 cases, each with the
  hypotheses' token ids, their scores and the no-speech probability;
- ``align.json``: ``align`` (teacher-forced decoder pass, median filter 7) for each input's greedy
  tokens, with the word pairs and token probabilities; one input is repeated with a hotword prompt
  to record how a prompt changes the attention (CTranslate2 aligns with its own prompt, so a prompt moves the attention);
- ``MANIFEST.sha256``.

Each case is a tokens-and-scores row: the Rust beam search must reproduce it. Torch is needed only
by CTranslate2's converter. No GPU is touched.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from wn_common import (
    SYNTH_VALID_FRAMES,
    dump_json,
    refuse_forbidden_gpu,
    synth_features,
    synth_layout,
    write_manifest,
)

HOTWORDS = 'zaboki ferunu'
DEFAULT_MAX_LENGTH = 96  # CTranslate2 decodes at most max_length / 2 tokens (whisper.cc)

# name -> generate() keywords, plus our own keys: language, task, timestamps, hotwords.
OPTION_SETS: dict[str, dict] = {
    'greedy': {'beam_size': 1},
    'greedy_rep1.2': {'beam_size': 1, 'repetition_penalty': 1.2},
    'greedy_timestamps': {'beam_size': 1, 'timestamps': True},
    'greedy_hotwords': {'beam_size': 1, 'hotwords': True},
    'greedy_no_suppress_blank': {'beam_size': 1, 'suppress_blank': False},
    'greedy_de': {'beam_size': 1, 'language': 'de'},
    'beam2_p1': {'beam_size': 2, 'patience': 1.0},
    'beam2_p2': {'beam_size': 2, 'patience': 2.0},
    'beam2_rep1.3': {'beam_size': 2, 'repetition_penalty': 1.3},
    'beam5_p1': {'beam_size': 5, 'patience': 1.0},
    'beam5_p2': {'beam_size': 5, 'patience': 2.0},
    'beam5_lp0': {'beam_size': 5, 'length_penalty': 0.0},
    'beam5_lp0.6': {'beam_size': 5, 'length_penalty': 0.6},
    'beam5_rep1.2': {'beam_size': 5, 'repetition_penalty': 1.2},
    'beam5_timestamps': {'beam_size': 5, 'timestamps': True},
    'beam5_hotwords': {'beam_size': 5, 'hotwords': True},
    'beam5_hotwords_timestamps': {'beam_size': 5, 'hotwords': True, 'timestamps': True},
    'beam5_hyp3': {'beam_size': 5, 'num_hypotheses': 3},
    'beam5_max12': {'beam_size': 5, 'max_length': 12},
    'beam5_de': {'beam_size': 5, 'language': 'de'},
    'beam5_translate': {'beam_size': 5, 'task': 'translate'},
    'beam8_p1': {'beam_size': 8, 'patience': 1.0},
    'beam8_p2': {'beam_size': 8, 'patience': 2.0},
    'beam8_timestamps_p2': {'beam_size': 8, 'patience': 2.0, 'timestamps': True},
    'greedy_max12': {'beam_size': 1, 'max_length': 12},
}
OWN_KEYS = {'language', 'task', 'timestamps', 'hotwords'}


def prompt_for(layout: dict, tok: Any, option: dict) -> list[int]:
    """The decoder prompt faster-whisper's ``get_prompt`` builds for these options."""
    prompt: list[int] = []
    if option.get('hotwords'):
        prompt += [layout['sot_prev'], *tok.encode(' ' + HOTWORDS, add_special_tokens=False).ids]
    prompt += [
        layout['sot'],
        layout['languages'][option.get('language', 'en')],
        layout[option.get('task', 'transcribe')],
    ]
    if not option.get('timestamps'):
        prompt.append(layout['no_timestamps'])
    return prompt


def convert(model_dir: Path, work: Path) -> Path:
    """Convert the synthetic Hugging Face model to CTranslate2 in ``work``; return its path."""
    from ctranslate2.converters import TransformersConverter

    target = work / 'ct2'
    TransformersConverter(str(model_dir), copy_files=['tokenizer.json']).convert(
        str(target), quantization=None, force=True
    )
    return target


def main() -> None:
    """Run the synthetic model through CTranslate2 and write the oracle outputs under ``--out``."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('--model', type=Path, required=True, help='gen_synth_model.py output directory')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument(
        '--work', type=Path, help='where the converted model goes (default: <out>/../ct2-work)'
    )
    ap.add_argument(
        '--threads', type=int, default=4, help='CTranslate2 intra-op threads (the host is shared)'
    )
    args = ap.parse_args()
    refuse_forbidden_gpu()

    import ctranslate2
    import numpy as np
    import transformers
    from tokenizers import Tokenizer

    layout = synth_layout()
    work = args.work or args.out.parent / 'ct2-work'
    work.mkdir(parents=True, exist_ok=True)
    ct2_dir = convert(args.model, work)
    tok = Tokenizer.from_file(str(args.model / 'tokenizer.json'))
    model = ctranslate2.models.Whisper(
        str(ct2_dir), device='cpu', compute_type='float32', intra_threads=args.threads
    )
    feats = synth_features()

    cases: list[dict[str, Any]] = []
    for name, option in OPTION_SETS.items():
        generate_kwargs = {k: v for k, v in option.items() if k not in OWN_KEYS}
        generate_kwargs.setdefault('max_length', DEFAULT_MAX_LENGTH)
        prompt = prompt_for(layout, tok, option)
        for i in range(feats.shape[0]):
            view = ctranslate2.StorageView.from_array(np.ascontiguousarray(feats[i : i + 1]))
            result = model.generate(
                view, [prompt], return_scores=True, return_no_speech_prob=True, **generate_kwargs
            )[0]
            cases.append(
                {
                    'option': name,
                    'input': i,
                    'prompt': prompt,
                    'sequences': [list(map(int, s)) for s in result.sequences_ids],
                    'scores': [float(s) for s in result.scores],
                    'no_speech_prob': float(result.no_speech_prob),
                }
            )

    aligns = []
    for label, option in (('plain', {}), ('hotwords', {'hotwords': True})):
        start = prompt_for(
            layout, tok, {**option, 'timestamps': True}
        )  # sot sequence, no <|notimestamps|>
        for i in range(feats.shape[0]):
            if label != 'plain' and i != 1:
                continue
            greedy = next(c for c in cases if c['option'] == 'greedy' and c['input'] == i)[
                'sequences'
            ][0]
            text = [t for t in greedy if t != layout['eot']]
            view = ctranslate2.StorageView.from_array(np.ascontiguousarray(feats[i : i + 1]))
            res = model.align(view, start, [text], SYNTH_VALID_FRAMES[i], median_filter_width=7)[0]
            aligns.append(
                {
                    'variant': label,
                    'input': i,
                    'start_sequence': start,
                    'text_tokens': text,
                    'num_frames': SYNTH_VALID_FRAMES[i],
                    'alignments': [[int(a), int(b)] for a, b in res.alignments],
                    'text_token_probs': [float(p) for p in res.text_token_probs],
                }
            )

    versions = {'ctranslate2': ctranslate2.__version__, 'transformers': transformers.__version__}
    dump_json(
        args.out / 'cases.json',
        {
            'oracle': 'O-synth-C',
            'versions': versions,
            'hotwords': HOTWORDS,
            'default_max_length': DEFAULT_MAX_LENGTH,
            'option_sets': OPTION_SETS,
            'cases': cases,
        },
    )
    dump_json(
        args.out / 'align.json',
        {
            'oracle': 'O-synth-C',
            'versions': versions,
            'median_filter_width': 7,
            'alignments': aligns,
        },
    )
    write_manifest(args.out)
    print(f'{len(cases)} cases, {len(aligns)} alignments -> {args.out}')


if __name__ == '__main__':
    main()
