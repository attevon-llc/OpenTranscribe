r"""Generate the data ot-pii reads, from the Python Presidio is run under (plan section 11.6).

    CUDA_VISIBLE_DEVICES= backend/venv/bin/python -I scripts/pii_oracle/gen_data.py \\
        --out engine/crates/ot-pii/data

ot-pii ports v0.7.0's Presidio pattern recognizers. Their behaviour depends on data that lives
in Python packages, and exact parity needs that data as Python sees it, so this script records:

* ``presidio.json``: every ported recognizer as the app's analyzer instantiates it
  (``pii_presidio._build_analyzer(use_gliner=False)``): patterns, scores, context words, regex
  flags, the phone regions and leniency, the context enhancer's parameters and the IBAN
  country formats; ``SpacyRecognizer`` with its NER label mapping (``ner``); the entities the
  analyzer supports (what it asks every recognizer for) and the app's ``_ENTITY_MAP`` keys. ot-pii carries these as code; its tests assert the two agree.
* ``phone_metadata.json``: the libphonenumber metadata of ``phonenumbers`` 9.0.43 for every
  region and non-geographic calling code, the fields ``parse``, ``is_valid_number`` and the
  matcher's VALID leniency read.
* ``python_unicode.json``: the Unicode predicates the ported code calls, per code point:
  Python ``re``'s ``\\d``, ``\\s`` and ``\\w`` (phonenumbers' patterns), the ``regex`` module's
  ``\\w`` and ``\\d`` (Presidio's patterns), ``unicodedata.digit`` and ``unicodedata.decimal``,
  and the phone matcher's Latin-letter and invalid-punctuation predicates.
* ``public_suffix_list.dat``: tldextract 5.4.0's bundled Public Suffix List snapshot, copied
  verbatim (MPL-2.0), with the sha256 of the suffixes tldextract parses from it.

CPU only, no network. Rerun after bumping presidio-analyzer, phonenumbers, tldextract or regex.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import string
import sys
import unicodedata
from collections.abc import Callable
from importlib import metadata
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
PORTED = (
    'CreditCardRecognizer',
    'UsBankRecognizer',
    'UsSsnRecognizer',
    'EmailRecognizer',
    'IbanRecognizer',
    'IpRecognizer',
    'PhoneRecognizer',
    'PatternRecognizer',
)
DESCS = (
    'general_desc',
    'fixed_line',
    'mobile',
    'toll_free',
    'premium_rate',
    'shared_cost',
    'personal_number',
    'voip',
    'pager',
    'uan',
    'voicemail',
)


def _provenance() -> dict[str, str]:
    out = {'python': sys.version.split()[0], 'unidata_version': unicodedata.unidata_version}
    for dist in ('presidio-analyzer', 'phonenumbers', 'tldextract', 'regex'):
        out[dist] = metadata.version(dist)
    return out


def _ranges(pred: Callable[[str], bool]) -> list[list[int]]:
    out: list[list[int]] = []
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF or not pred(chr(cp)):
            continue
        if out and out[-1][1] == cp - 1:
            out[-1][1] = cp
        else:
            out.append([cp, cp])
    return out


def _values(fn: Callable[[str, int], int]) -> list[list[int]]:
    """``[[first, last, value_of_first]]`` runs where the value rises by one per code point."""
    out: list[list[int]] = []
    for cp in range(0x110000):
        if 0xD800 <= cp <= 0xDFFF:
            continue
        value = fn(chr(cp), -1)
        if value < 0:
            continue
        if out and out[-1][1] == cp - 1 and out[-1][2] + (cp - out[-1][0]) == value:
            out[-1][1] = cp
        else:
            out.append([cp, cp, value])
    return out


def unicode_tables() -> dict[str, Any]:
    """Build the Unicode class tables the Rust port needs, from Python ``re`` and ``regex``."""
    import regex
    from phonenumbers.phonenumbermatcher import PhoneNumberMatcher

    def py(pattern: str) -> Callable[[str], bool]:
        compiled = re.compile(pattern)
        return lambda ch: compiled.fullmatch(ch) is not None

    def mrab(pattern: str) -> Callable[[str], bool]:
        compiled = regex.compile(pattern, flags=regex.IGNORECASE | regex.MULTILINE | regex.DOTALL)
        return lambda ch: compiled.fullmatch(ch) is not None

    return {
        'provenance': _provenance(),
        're_digit': _ranges(py(r'\d')),
        're_space': _ranges(py(r'\s')),
        're_word': _ranges(py(r'\w')),
        'mrab_word': _ranges(mrab(r'\w')),
        'mrab_digit': _ranges(mrab(r'\d')),
        'digit_value': _values(unicodedata.digit),
        'decimal_value': _values(unicodedata.decimal),
        'latin_letter': _ranges(PhoneNumberMatcher._is_latin_letter),
        'invalid_punctuation': _ranges(PhoneNumberMatcher._is_invalid_punctuation_symbol),
        'folds': case_folds(),
    }


def _non_ascii(pred: Callable[[str], bool]) -> list[int]:
    return [cp for cp in range(0x80, 0x110000) if not 0xD800 <= cp <= 0xDFFF and pred(chr(cp))]


def case_folds() -> dict[str, dict[str, list[int]]]:
    """For each ASCII letter, the non-ASCII code points each engine matches under IGNORECASE.

    As a literal and as a one-letter class, which the ``regex`` module answers differently
    (its ``[i]`` matches ``ı``, its ``i`` matches ``İ``). A range ``[A-Z]`` must equal the union
    of its letters' classes; that is asserted, because the Rust side builds ranges that way.
    """
    import regex

    out: dict[str, dict[str, list[int]]] = {}
    letters = string.ascii_letters
    for name, engine, flag in (('re', re, re.I), ('mrab', regex, regex.I)):
        anyone = engine.compile('|'.join(letters + ''.join(f'[{c}]' for c in letters)), flag)
        candidates = _non_ascii(lambda ch, a=anyone: a.fullmatch(ch) is not None)
        literal: dict[str, list[int]] = {}
        klass: dict[str, list[int]] = {}
        for letter in letters:
            lit = engine.compile(letter, flag)
            cls = engine.compile(f'[{letter}]', flag)
            literal[letter] = [cp for cp in candidates if lit.fullmatch(chr(cp))]
            klass[letter] = [cp for cp in candidates if cls.fullmatch(chr(cp))]
        for lo, hi in (('A', 'Z'), ('a', 'z'), ('A', 'F'), ('a', 'f')):
            rng = engine.compile(f'[{lo}-{hi}]', flag)
            want = sorted({cp for c in letters if lo <= c <= hi for cp in klass[c]})
            got = [cp for cp in candidates if rng.fullmatch(chr(cp))]
            if got != want:
                raise SystemExit(f'{name} [{lo}-{hi}] is not the union of its letters')
        out[f'{name}_literal'] = literal
        out[f'{name}_class'] = klass
    return out


def _desc(desc: Any) -> dict[str, Any] | None:
    if desc is None:
        return None
    return {
        'pattern': desc.national_number_pattern,
        'possible_length': list(desc.possible_length or ()),
        'possible_length_local_only': list(desc.possible_length_local_only or ()),
    }


def _region(meta: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        'id': meta.id,
        'country_code': meta.country_code,
        'international_prefix': meta.international_prefix,
        'national_prefix': meta.national_prefix,
        'national_prefix_for_parsing': meta.national_prefix_for_parsing,
        'national_prefix_transform_rule': meta.national_prefix_transform_rule,
        'leading_digits': meta.leading_digits,
        'same_mobile_and_fixed_line_pattern': bool(meta.same_mobile_and_fixed_line_pattern),
        'number_format': [
            {
                'pattern': f.pattern,
                'leading_digits_pattern': list(f.leading_digits_pattern),
                'national_prefix_formatting_rule': f.national_prefix_formatting_rule,
                'national_prefix_optional_when_formatting': bool(
                    f.national_prefix_optional_when_formatting
                ),
            }
            for f in meta.number_format
        ],
    }
    for name in DESCS:
        out[name] = _desc(getattr(meta, name))
    return out


def phone_metadata() -> dict[str, Any]:
    """Dump the phonenumbers metadata per region and non-geographic code."""
    from phonenumbers import COUNTRY_CODE_TO_REGION_CODE
    from phonenumbers.phonemetadata import PhoneMetadata

    regions: dict[str, Any] = {}
    nongeo: dict[str, Any] = {}
    for cc, codes in sorted(COUNTRY_CODE_TO_REGION_CODE.items()):
        for code in codes:
            if code == '001':
                meta = PhoneMetadata.metadata_for_nongeo_region(cc, None)
                if meta is not None:
                    nongeo[str(cc)] = _region(meta)
                continue
            meta = PhoneMetadata.metadata_for_region(code, None)
            if meta is not None:
                regions[code] = _region(meta)
    from phonenumbers import phonenumbermatcher as pm
    from phonenumbers import phonenumberutil as pu

    compiled = {
        'PATTERN': pm._PATTERN,
        'MATCHING_BRACKETS': pm._MATCHING_BRACKETS,
        'PUB_PAGES': pm._PUB_PAGES,
        'SLASH_SEPARATED_DATES': pm._SLASH_SEPARATED_DATES,
        'TIME_STAMPS': pm._TIME_STAMPS,
        'TIME_STAMPS_SUFFIX': pm._TIME_STAMPS_SUFFIX,
        'LEAD_PATTERN': pm._LEAD_PATTERN,
        'SECOND_NUMBER_START_PATTERN': pu._SECOND_NUMBER_START_PATTERN,
        'UNWANTED_END_CHAR_PATTERN': pu._UNWANTED_END_CHAR_PATTERN,
        'VALID_START_CHAR_PATTERN': pu._VALID_START_CHAR_PATTERN,
        'PLUS_CHARS_PATTERN': pu._PLUS_CHARS_PATTERN,
        'CAPTURING_DIGIT_PATTERN': pu._CAPTURING_DIGIT_PATTERN,
        'EXTN_PATTERN': pu._EXTN_PATTERN,
        'VALID_PHONE_NUMBER_PATTERN': pu._VALID_PHONE_NUMBER_PATTERN,
        'VALID_ALPHA_PHONE_PATTERN': pu._VALID_ALPHA_PHONE_PATTERN,
    }
    patterns = {name: [p.pattern, p.flags] for name, p in compiled.items()}
    patterns['INNER_MATCHES'] = [[p.pattern, p.flags] for p in pm._INNER_MATCHES]
    return {
        'provenance': _provenance(),
        'patterns': patterns,
        'max_length_for_nsn': pu._MAX_LENGTH_FOR_NSN,
        'min_length_for_nsn': pu._MIN_LENGTH_FOR_NSN,
        'max_input_string_length': pu._MAX_INPUT_STRING_LENGTH,
        'supported_regions': sorted(pu.SUPPORTED_REGIONS),
        'country_code_to_region_code': [
            [cc, list(codes)] for cc, codes in sorted(COUNTRY_CODE_TO_REGION_CODE.items())
        ],
        'regions': regions,
        'nongeo': nongeo,
    }


def presidio_config() -> dict[str, Any]:
    """Dump the Presidio analyzer configuration: recognizers, patterns and context."""
    os.environ.setdefault('TESTING', '1')
    os.environ.setdefault('TEMP_DIR', str(REPO / '.claude' / 'tmp' / 'pii-oracle'))
    sys.path.insert(0, str(REPO / 'backend'))
    from presidio_analyzer.predefined_recognizers.generic import iban_patterns

    from app.services.redaction.detectors import pii_presidio

    analyzer = pii_presidio._build_analyzer(use_gliner=False)
    recognizers = []
    order = []
    for rec in analyzer.registry.get_recognizers(language='en', all_fields=True):
        order.append(rec.name)
        if rec.score_thresholds:
            raise SystemExit(f'{rec.name} sets score_thresholds; ot-pii applies the engine default')
        if rec.name not in PORTED:
            continue
        entry: dict[str, Any] = {
            'name': rec.name,
            'entities': list(rec.supported_entities),
            'context': list(rec.context or []),
        }
        if hasattr(rec, 'patterns'):
            entry['flags'] = int(rec.global_regex_flags)
            entry['patterns'] = [[p.name, p.regex, p.score] for p in rec.patterns]
        else:
            entry['regions'] = list(rec.supported_regions)
            entry['leniency'] = rec.leniency
            entry['score'] = rec.SCORE
        recognizers.append(entry)
    enhancer = analyzer.context_aware_enhancer
    return {
        'provenance': _provenance(),
        'registry_order': order,
        'recognizers': recognizers,
        'ner': spacy_ner(analyzer),
        'supported_entities': sorted(analyzer.get_supported_entities(language='en')),
        'app_entities': sorted(pii_presidio._ENTITY_MAP),
        'enhancer': {
            'context_similarity_factor': enhancer.context_similarity_factor,
            'min_score_with_context_similarity': enhancer.min_score_with_context_similarity,
            'context_prefix_count': enhancer.context_prefix_count,
            'context_suffix_count': enhancer.context_suffix_count,
            'context_matching_mode': enhancer.context_matching_mode,
        },
        'default_score_threshold': analyzer.default_score_threshold,
        'iban_regex_per_country': dict(sorted(iban_patterns.regex_per_country.items())),
    }


def spacy_ner(analyzer: Any) -> dict[str, Any]:
    """``SpacyRecognizer`` and the ``NerModelConfiguration`` its ``SpacyNlpEngine`` applies.

    The app passes no ``ner_model_configuration``, so these are Presidio's defaults; recorded
    rather than assumed, so a Presidio bump that changes them shows up as a data diff.
    """
    from presidio_analyzer.predefined_recognizers import SpacyRecognizer

    (rec,) = [r for r in analyzer.registry.recognizers if isinstance(r, SpacyRecognizer)]
    conf = analyzer.nlp_engine.ner_model_configuration
    return {
        'name': rec.name,
        'supported_entities': sorted(rec.supported_entities),
        'context': list(rec.context or []),
        'score_thresholds': dict(rec.score_thresholds),
        'default_score': conf.default_score,
        'labels_to_ignore': sorted(conf.labels_to_ignore),
        'mapping': [[k, v] for k, v in conf.model_to_presidio_entity_mapping.items()],
        'low_score_entity_names': sorted(conf.low_score_entity_names),
        'low_confidence_score_multiplier': conf.low_confidence_score_multiplier,
    }


def copy_suffix_list(out: Path) -> dict[str, Any]:
    """Copy the bundled public suffix list into ``out`` and describe it."""
    import tldextract
    from tldextract.suffix_list import extract_tlds_from_suffix_list

    snapshot = Path(tldextract.__file__).parent / '.tld_set_snapshot'
    target = out / 'public_suffix_list.dat'
    shutil.copyfile(snapshot, target)
    public, private = extract_tlds_from_suffix_list(snapshot.read_text(encoding='utf-8'))
    # ot-pii decodes an `xn--` label with plain Punycode and skips idna's check_label. That is
    # only the same as tldextract's `_decode_punycode` if every non-ASCII public suffix label
    # survives idna's round trip and no label is itself an A-label; both are recorded here and
    # asserted by the Rust tests.
    import idna

    labels = sorted({label for suffix in public for label in suffix.split('.')})
    unicode_labels = [label for label in labels if not label.isascii() and label not in '*']
    roundtrip_failures = []
    for label in unicode_labels:
        try:
            if idna.decode(idna.encode(label).decode('ascii').lower()) != label:
                roundtrip_failures.append(label)
        except (UnicodeError, IndexError):
            roundtrip_failures.append(label)
    return {
        'unicode_labels': len(unicode_labels),
        'idna_roundtrip_failures': roundtrip_failures,
        'a_labels': [label for label in labels if label.startswith('xn--')],
        'public_count': len(public),
        'private_count': len(private),
        'public_sha256': hashlib.sha256('\n'.join(public).encode()).hexdigest(),
        'file_sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
    }


def _write(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')


def main() -> int:
    """Write all generated data files into ``--out``."""
    parser = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    parser.add_argument('--out', type=Path, default=REPO / 'engine/crates/ot-pii/data')
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    config = presidio_config()
    config['public_suffix_list'] = copy_suffix_list(args.out)
    _write(args.out / 'presidio.json', config)
    _write(args.out / 'phone_metadata.json', phone_metadata())
    _write(args.out / 'python_unicode.json', unicode_tables())
    for name in ('presidio.json', 'phone_metadata.json', 'python_unicode.json'):
        print(f'{name}: {(args.out / name).stat().st_size} bytes')
    return 0


if __name__ == '__main__':
    sys.exit(main())
