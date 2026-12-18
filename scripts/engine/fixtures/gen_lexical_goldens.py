#!/usr/bin/env python3
"""Write the goldens and data files of the engine's lexical tools (``Text.Stem`` and friends).

The oracle is NLTK 3.10.4 itself: ``SnowballStemmer(name).stem`` for the stems, the ``stopwords``
corpus for the lists, and ``nltk.word_tokenize`` (Punkt's English sentences, then the Treebank
rules) for the word tokens, with ``preserve_line=True`` as well so the Treebank rules are held
to NLTK without Punkt. The engine embeds the NLTK stopword lists as data files; this script
writes those files from the corpus byte for byte, so the data's provenance is the corpus and a
changed NLTK pin or corpus shows as a diff.

NLTK is no longer installed by the backend. The oracle runs in the pinned v0.7.0 backend image
(``davidamacey/opentranscribe-backend:v0.7.0``, NLTK 3.10.4, with ``NLTK_DATA`` pointing at the
model cache's ``nltk_data``), mounting the repository and running this script there.

Outputs:

* ``backend/tests/fixtures/engine_lexical/lexical.json``: stems, lists and tokens per case;
* ``engine/crates/ot-engine-text/src/native/lexical/stopwords/<language>.txt``: one file per
  NLTK stopword list, plus ``README.md`` with their source and licence.

The Rust tests (``tests/lexical_goldens.rs``) compare the engine to the JSON;
``backend/tests/unit/tooling/test_engine_lexical_goldens_current.py`` runs ``--check``::

    backend/venv/bin/python scripts/engine/fixtures/gen_lexical_goldens.py            # write
    backend/venv/bin/python scripts/engine/fixtures/gen_lexical_goldens.py --check    # diff only
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import nltk
from lexical_cases import NOT_NLTK_EXACT, SNOWBALL, stem_words, token_cases
from nltk.corpus import stopwords
from nltk.data import find as nltk_find
from nltk.stem.snowball import SnowballStemmer
from nltk.tokenize import NLTKWordTokenizer
from sentence_cases import REPO

OUT = REPO / 'backend' / 'tests' / 'fixtures' / 'engine_lexical' / 'lexical.json'
DATA = REPO / 'engine' / 'crates' / 'ot-engine-text' / 'src' / 'native' / 'lexical' / 'stopwords'
COMMAND = 'backend/venv/bin/python scripts/engine/fixtures/gen_lexical_goldens.py'
SCHEMA = 'ot-lexical-golden/v1'
TREEBANK = NLTKWordTokenizer()

README = """# NLTK stopword lists

Byte-for-byte copies of NLTK's `stopwords` corpus (NLTK 3.10.4's data package), one file per
language, embedded in the engine by `native/lexical/mod.rs`. Written by
`scripts/engine/fixtures/gen_lexical_goldens.py`; do not edit by hand.

Source: the lists come from the Snowball project's stopword files as distributed in
`nltk_data` (`corpora/stopwords/README`: PostgreSQL's snowball stopword directory; Romanian from
arlc.ro; English, German, Kazakh, Nepali, Azerbaijani, Greek and Indonesian lists augmented or
added in nltk_data pull requests). Licence: nltk_data is distributed under the Apache License 2.0
with NLTK; the Snowball lists are BSD-3-Clause (https://snowballstem.org/license.html).
"""


def corpus_dir() -> Path:
    """The ``corpora/stopwords`` directory NLTK reads."""
    return Path(str(nltk_find('corpora/stopwords')))


def stopword_files() -> dict[str, bytes]:
    """Every list of the corpus on disk as its file's bytes, by language name (the README is not one)."""
    root = corpus_dir()
    names = sorted(p.name for p in root.iterdir() if p.is_file() and p.name != 'README')
    return {name: (root / name).read_bytes() for name in names}


def stems() -> dict[str, list[list[str]]]:
    """``[word, stem]`` pairs per Snowball language, NLTK stemming the lowercased word.

    Every caller stems lowercase words (the engine lowercases first), so that is the contract.
    """
    out: dict[str, list[list[str]]] = {}
    for language in sorted(SNOWBALL.values()):
        if language in NOT_NLTK_EXACT:
            continue
        stemmer = SnowballStemmer(language)
        words = stem_words(language, stopwords.words(language))
        out[language] = [[w, stemmer.stem(w.lower())] for w in words]
    return out


def tokens() -> list[dict[str, Any]]:
    """Word tokens per case, with Punkt (``word_tokenize``) and without (the Treebank rules)."""
    cases = []
    for name, text in token_cases():
        cases.append(
            {
                'name': name,
                'text': text,
                'word_tokenize': nltk.word_tokenize(text),
                'treebank': TREEBANK.tokenize(text),
            }
        )
    return cases


def build() -> dict[str, Any]:
    """The whole golden file."""
    files = stopword_files()
    return {
        'schema': SCHEMA,
        'command': COMMAND,
        'oracle': {
            'nltk': nltk.__version__,
            'stopwords_sha256': {n: hashlib.sha256(b).hexdigest() for n, b in files.items()},
        },
        'stopwords': {n: stopwords.words(n) for n in files},
        'stems': stems(),
        'tokens': tokens(),
    }


def render(golden: dict[str, Any]) -> str:
    """The file's bytes: stable key order, non-ASCII kept readable."""
    return json.dumps(golden, ensure_ascii=False, indent=1) + '\n'


def expected_data() -> dict[Path, bytes]:
    """The data files the engine embeds."""
    # A final newline is the repository's file convention; it does not change the words.
    files = {
        DATA / f'{n}.txt': b if b.endswith(b'\n') else b + b'\n'
        for n, b in stopword_files().items()
    }
    files[DATA / 'README.md'] = README.encode()
    return files


def main() -> int:
    """Write the goldens and data, or with ``--check`` fail when the disk is not what they are."""
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--check', action='store_true', help='compare with the files on disk only')
    ap.add_argument('--out', type=Path, default=OUT)
    args = ap.parse_args()
    text = render(build())
    data = expected_data()
    if args.check:
        stale = (
            []
            if args.out.is_file() and args.out.read_text(encoding='utf-8') == text
            else [args.out]
        )
        stale += [p for p, b in data.items() if not p.is_file() or p.read_bytes() != b]
        stale += [p for p in DATA.glob('*.txt') if p not in data] if DATA.is_dir() else []
        for path in stale:
            print(f'{path} is out of date; run: {COMMAND}', file=sys.stderr)
        return 1 if stale else 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding='utf-8')
    DATA.mkdir(parents=True, exist_ok=True)
    for path, content in data.items():
        path.write_bytes(content)
    print(f'wrote {len(json.loads(text)["tokens"])} token cases and {len(data) - 1} lists')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
