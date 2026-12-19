#!/usr/bin/env python3
r"""Tokenizer goldens for ``ot-engine-text`` (RF-T1): ids, masks, types and code point offsets.

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 scripts/bench/run-in-v070.sh -I \\
        scripts/bench/model_parity/oracle_tokenizer.py \\
        engine/crates/ot-engine-text/tests/fixtures/tokenizer

Reads ``tokenizer.json`` from the fixture directory and writes ``goldens.json`` there. The calls
are the ones the Python app makes through ``transformers``: ``tok(texts, padding=True,
truncation=True, max_length=N, return_offsets_mapping=True)`` for single texts (toxicity
pipeline, sentence-transformers) and ``tok(queries, passages, ...)`` for cross-encoder pairs
(``truncation=True`` is ``longest_first``). ``offset_mapping`` holds Python ``str`` indices,
which are code points: a Rust tokenizer that reports UTF-8 byte offsets differs from it on
every non-ASCII input below. The Rust test is
``cargo test -p ot-engine-text --test tokenizer_parity``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

# Short and long, ASCII and not: accents, CJK (split per character by the BERT normaliser),
# emoji (unknown to the vocabulary), combining marks, right-to-left script, and a text longer
# than max_length so truncation shows.
TEXTS = [
    'The team agreed to ship the pricing update next week.',
    'Zoë met 東京 investors at the café 😀 on Tuesday.',
    'été — naïve coöperation, résumé',
    'مرحبا بالعالم and hello world',
    '',
    'word ' * 40,
]
QUERY = 'When does the pricing update ship?'
PASSAGES = [
    'The pricing update ships next week, said Zoë.',
    '東京 revenue grew 12% year on year 😀 ' * 4,
    '',
]
MAX_LENGTH = 16
PAIR_MAX_LENGTH = 24


def _batch(encoded: dict, n: int) -> list[dict]:
    return [
        {
            'ids': encoded['input_ids'][i],
            'attention_mask': encoded['attention_mask'][i],
            'type_ids': encoded['token_type_ids'][i],
            'offsets': [list(o) for o in encoded['offset_mapping'][i]],
        }
        for i in range(n)
    ]


def main(fixture_dir: Path) -> None:
    """Write ``goldens.json`` next to ``tokenizer.json``."""
    from transformers import PreTrainedTokenizerFast  # heavy and optional: `--help` needs none

    specials = {
        'pad_token': '[PAD]',
        'cls_token': '[CLS]',
        'sep_token': '[SEP]',
        'unk_token': '[UNK]',
    }
    tok = PreTrainedTokenizerFast(tokenizer_file=str(fixture_dir / 'tokenizer.json'), **specials)
    common = {
        'padding': True,
        'truncation': True,
        'return_offsets_mapping': True,
        'return_token_type_ids': True,
    }
    singles = tok(TEXTS, max_length=MAX_LENGTH, **common)
    pairs = tok([QUERY] * len(PASSAGES), PASSAGES, max_length=PAIR_MAX_LENGTH, **common)
    out = {
        'note': 'written by scripts/bench/model_parity/oracle_tokenizer.py; do not edit',
        'pad_token': '[PAD]',
        'single': {
            'max_length': MAX_LENGTH,
            'texts': TEXTS,
            'encoded': _batch(singles, len(TEXTS)),
        },
        'pair': {
            'max_length': PAIR_MAX_LENGTH,
            'query': QUERY,
            'passages': PASSAGES,
            'encoded': _batch(pairs, len(PASSAGES)),
        },
    }
    (fixture_dir / 'goldens.json').write_text(json.dumps(out, ensure_ascii=False, indent=1) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument('fixture_dir', type=Path, help='directory holding tokenizer.json')
    main(parser.parse_args().fixture_dir)
