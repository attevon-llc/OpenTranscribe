#!/usr/bin/env python3
"""Write the goldens of the engine's search sentence splitter (``Text.Sentences``).

The oracle is NLTK 3.10.4 itself, with the ``punkt_tab`` parameters of the model volume, and the
policy search chunking used while it ran in Python: a language NLTK has a model for is split by
that model; a language it has none for, whose text has no spaces between words (CJK, Thai, Lao,
Myanmar, Khmer) or uses a terminator no model knows (the danda, the ellipsis characters), is split
by a regular expression; anything else is split by the English model. The oracle is written out
here, in full and over NLTK directly, because the Python module that held it was deleted when the
engine took the job over; ``--check`` keeps the goldens from rotting against the NLTK pin.

NLTK is no longer installed by the backend. The oracle runs in the pinned v0.7.0 backend image
(``davidamacey/opentranscribe-backend:v0.7.0``, NLTK 3.10.4, with ``NLTK_DATA`` pointing at the
model cache's ``nltk_data``), mounting the repository and running this script there.

Output: ``backend/tests/fixtures/engine_sentences/sentences.json``, one entry per case of
``sentence_cases.py`` with the sentences as code point ranges and as text (the range convention is
part of the contract, so the test slices the input by them and compares). The Rust test
``engine/crates/ot-engine-text/tests/sentences_goldens.rs`` compares the engine's reply to them
exactly; ``backend/tests/unit/tooling/test_engine_sentences_goldens_current.py`` runs ``--check``::

    backend/venv/bin/python scripts/engine/fixtures/gen_sentence_goldens.py            # write
    backend/venv/bin/python scripts/engine/fixtures/gen_sentence_goldens.py --check    # diff only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

import nltk
from nltk.data import find as nltk_find
from nltk.data import load as nltk_load
from sentence_cases import REPO, all_cases

OUT = REPO / 'backend' / 'tests' / 'fixtures' / 'engine_sentences' / 'sentences.json'
COMMAND = 'backend/venv/bin/python scripts/engine/fixtures/gen_sentence_goldens.py'
SCHEMA = 'ot-sentences-golden/v1'

#: ISO 639-1 to NLTK's ``punkt_tab`` language directory.
PUNKT_LANGUAGES = {
    'cs': 'czech',
    'da': 'danish',
    'nl': 'dutch',
    'en': 'english',
    'et': 'estonian',
    'fi': 'finnish',
    'fr': 'french',
    'de': 'german',
    'el': 'greek',
    'it': 'italian',
    'no': 'norwegian',
    'pl': 'polish',
    'pt': 'portuguese',
    'ru': 'russian',
    'sl': 'slovene',
    'es': 'spanish',
    'sv': 'swedish',
    'tr': 'turkish',
}

# Scripts written without spaces between words. Hangul is left out on purpose: Korean has spaces.
NO_SPACE_SCRIPT = (
    '぀-ヿ'  # hiragana, katakana
    '㐀-䶿'  # CJK extension A
    '一-鿿'  # CJK unified ideographs
    '豈-﫿'  # CJK compatibility ideographs
    'ｦ-ﾟ'  # halfwidth katakana
    '฀-๿'  # Thai
    '຀-໿'  # Lao
    'က-႟'  # Myanmar
    'ក-៿'  # Khmer
)
NO_SPACE_CHAR = re.compile(f'[{NO_SPACE_SCRIPT}]')
FOREIGN_TERMINATOR = re.compile('[。！？।॥…‥]')
SENTENCE_SPLIT = re.compile('(?<=[.!?])\\s+|(?<=[。！？…‥।॥])\\s*')

_tokenizers: dict[str, Any] = {}


def punkt(name: str) -> Any:
    """The NLTK tokenizer of a language directory, or English when it is not installed."""
    if name not in _tokenizers:
        try:
            _tokenizers[name] = nltk_load(f'tokenizers/punkt_tab/{name}.pickle')
        except LookupError:
            _tokenizers[name] = punkt('english')
    return _tokenizers[name]


def punkt_can_read(text: str, language: str | None) -> bool:
    """Whether a punkt model is a sensible splitter for ``text`` (the old chunker's rule)."""
    if language in PUNKT_LANGUAGES:
        return True
    return not (NO_SPACE_CHAR.search(text) or FOREIGN_TERMINATOR.search(text))


def regex_spans(text: str) -> list[tuple[int, int]]:
    """The non-blank pieces of ``SENTENCE_SPLIT.split(text)`` as code point ranges."""
    spans: list[tuple[int, int]] = []
    start = 0
    for match in [*SENTENCE_SPLIT.finditer(text), None]:
        end = len(text) if match is None else match.start()
        if text[start:end].strip():
            spans.append((start, end))
        if match is not None:
            start = match.end()
    pieces = [s for s in SENTENCE_SPLIT.split(text) if s.strip()]
    assert [text[a:b] for a, b in spans] == pieces, 'finditer and split disagree'
    return spans


def split(text: str, language: str | None) -> list[tuple[int, int]]:
    """The oracle: sentence ranges of ``text`` in code points."""
    if not text or not text.strip():
        return []
    if punkt_can_read(text, language):
        tokenizer = punkt(PUNKT_LANGUAGES.get(language or '', 'english'))
        spans = [tuple(s) for s in tokenizer.span_tokenize(text)]
        assert [text[a:b] for a, b in spans] == tokenizer.tokenize(text)
        return spans
    return regex_spans(text)


def oracle_meta() -> dict[str, Any]:
    """The NLTK version and the hash of every punkt parameter file the cases read."""
    hashes: dict[str, dict[str, str]] = {}
    for name in sorted(set(PUNKT_LANGUAGES.values())):
        try:
            params = Path(str(nltk_find(f'tokenizers/punkt_tab/{name}')))
        except LookupError as exc:
            raise SystemExit(f'NLTK punkt_tab ({name}) is not installed: {exc}') from exc
        hashes[name] = {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(params.iterdir())
        }
    return {'nltk': nltk.__version__, 'punkt_tab_sha256': hashes}


def build() -> dict[str, Any]:
    """The whole golden file."""
    cases = []
    for name, language, text in all_cases():
        spans = split(text, language)
        cases.append(
            {
                'name': name,
                'language': language,
                'text': text,
                'spans': [list(s) for s in spans],
                'sentences': [text[a:b] for a, b in spans],
            }
        )
    return {'schema': SCHEMA, 'command': COMMAND, 'oracle': oracle_meta(), 'cases': cases}


def render(golden: dict[str, Any]) -> str:
    """The file's bytes: stable key order, non-ASCII kept readable."""
    return json.dumps(golden, ensure_ascii=False, indent=1) + '\n'


def main() -> int:
    """Write the goldens, or with ``--check`` fail when the file on disk is not what they are."""
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--check', action='store_true', help='compare with the file on disk only')
    ap.add_argument('--out', type=Path, default=OUT)
    args = ap.parse_args()
    text = render(build())
    if args.check:
        if not args.out.is_file() or args.out.read_text(encoding='utf-8') != text:
            print(f'{args.out} is out of date; run: {COMMAND}', file=sys.stderr)
            return 1
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding='utf-8')
    print(f'wrote {len(json.loads(text)["cases"])} cases to {args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
