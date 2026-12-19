r"""Generate the data tables ot-spacy reads, from the Python spaCy is run under (plan §4.2 items 2-4).

    scripts/bench/run-in-v070.sh --rw engine/crates/ot-spacy/data -I scripts/bench/spacy_oracle/gen_tables.py         --out engine/crates/ot-spacy/data

spaCy's lexeme attributes call ``str.lower``, ``str.isalpha``, ``str.isupper``, ``str.isdigit``,
``str.isspace`` and ``unicodedata.category``, and its tokenizer patterns run on Python's ``re``,
whose ``\w``, ``\d`` and ``\s`` are CPython's own Unicode predicates. Rust's ``char`` methods and
the ``regex`` crate's classes follow a different Unicode version and different definitions
(``\w`` and ``is_alphabetic`` include combining marks; Python's do not), so exact parity needs
CPython's answers, which this script records for every code point:

* ``python_unicode.json``: inclusive code-point ranges for each predicate, the full lowercase
  mapping of every character it changes, and the two properties ``str.lower`` uses for the
  final sigma (cased and case-ignorable, measured through ``str.lower`` itself, because CPython
  does not expose them).
* ``symbols.json``: ``spacy.symbols.NAMES``; ``StringStore`` returns these ids instead of hashes.
* ``lang_en.json``: the English stop words, ``BASE_NORMS`` and ``like_num`` word lists, which are
  language code in spaCy rather than package data.

Each file records the interpreter, ``unicodedata.unidata_version`` and the spaCy version, and the
Rust side refuses a file whose versions it was not built for. CPU only, no network, no model.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections.abc import Callable
from pathlib import Path

SIGMA = 'Σ'
FINAL_SIGMA = 'ς'


def _ranges(pred: Callable[[str], bool]) -> list[list[int]]:
    out: list[list[int]] = []
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF:
            continue
        if not pred(chr(cp)):
            continue
        if out and out[-1][1] == cp - 1:
            out[-1][1] = cp
        else:
            out.append([cp, cp])
    return out


def _is_final_after(prefix: str) -> bool:
    return (prefix + SIGMA).lower().endswith(FINAL_SIGMA)


def _provenance() -> dict[str, str]:
    import spacy

    return {
        'python': sys.version.split()[0],
        'unidata_version': unicodedata.unidata_version,
        'spacy': spacy.__version__,
        'generator': 'scripts/bench/spacy_oracle/gen_tables.py',
    }


def unicode_tables() -> dict[str, object]:
    """Build the Unicode case and character-class tables the Rust port reads."""
    word = re.compile(r'\w')
    digit = re.compile(r'\d')
    space = re.compile(r'\s')
    lower_map: dict[str, str] = {}
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF or cp == ord(SIGMA):
            continue
        ch = chr(cp)
        low = ch.lower()
        if low != ch:
            lower_map[f'{cp:X}'] = low
    # str.lower's final-sigma rule scans past case-ignorable characters to a cased one. Measured:
    # after "1" (neither cased nor ignorable), c+SIGMA is final iff c is cased and not ignorable;
    # after "A" (cased), it is final iff c is ignorable or cased.
    cased_not_ignorable = _ranges(lambda c: _is_final_after(c))
    ignorable = _ranges(lambda c: _is_final_after('A' + c) and not _is_final_after(c))
    return {
        'provenance': _provenance(),
        'isspace': _ranges(str.isspace),
        'isalpha': _ranges(str.isalpha),
        'isdigit': _ranges(str.isdigit),
        'isupper': _ranges(str.isupper),
        'punct': _ranges(lambda c: unicodedata.category(c).startswith('P')),
        're_word': _ranges(lambda c: word.fullmatch(c) is not None),
        're_digit': _ranges(lambda c: digit.fullmatch(c) is not None),
        're_space': _ranges(lambda c: space.fullmatch(c) is not None),
        'cased_not_ignorable': cased_not_ignorable,
        'case_ignorable': ignorable,
        'lower': lower_map,
    }


def symbol_table() -> dict[str, object]:
    """Return the spaCy symbol names table."""
    from spacy.symbols import NAMES

    return {'provenance': _provenance(), 'names': list(NAMES)}


def english_tables() -> dict[str, object]:
    """Return the English stop words, lexical-attribute data and norm exceptions."""
    from spacy.lang.en import lex_attrs as en_lex
    from spacy.lang.en.stop_words import STOP_WORDS
    from spacy.lang.norm_exceptions import BASE_NORMS

    return {
        'provenance': _provenance(),
        'stop_words': sorted(STOP_WORDS),
        'base_norms': dict(sorted(BASE_NORMS.items())),
        'num_words': list(en_lex._num_words),
        'ordinal_words': list(en_lex._ordinal_words),
    }


def main() -> int:
    """Write the generated tables as JSON files under ``--out``."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        '--out', type=Path, required=True, help='directory to write the JSON tables into'
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for name, build in (
        ('python_unicode.json', unicode_tables),
        ('symbols.json', symbol_table),
        ('lang_en.json', english_tables),
    ):
        path = args.out / name
        path.write_text(
            json.dumps(build(), ensure_ascii=False, separators=(',', ':')) + '\n', encoding='utf-8'
        )
        print(f'wrote {path}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
