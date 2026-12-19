"""Python spaCy oracle for the whole en_core_web_sm pipeline in ot-spacy (RF-S3, plan §4.2-4.3).

    PY="env CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 scripts/bench/run-in-v070.sh -I"
    $PY scripts/bench/spacy_oracle/dump_pipeline.py --in-house --out FILE        (committed goldens)
    $PY scripts/bench/spacy_oracle/dump_pipeline.py --inputs DOCS.jsonl --out FILE  (E21 / B3, not committed)

Runs ``spacy.load("en_core_web_sm")`` (spaCy 3.8.18, model 3.8.0) on every document exactly as
``Language.__call__`` does (``spacy/language.py:1041-1061``: the tokenizer, then each enabled
component in ``nlp.pipeline`` order), and records what the attribute ruler received from the
neural components (the tagger's tags and the deprojectivized parse, read just before
``attribute_ruler`` runs) so the rule half can be tested without the model weights. Per document
it writes one JSON line::

    {"id", "text",
     "nn": {"tags": [...], "heads": [...], "deps": [...]},
     "tokens": [[idx, len, spacy, tag_, pos_, morph, has_morph, lemma_, head, dep_,
                 sent_start, is_stop, is_punct], ...],
     "ents": [[start, end, label_, start_char, end_char], ...]}

after a header line ``{"provenance", "inputs", "columns"}``. ``idx``, ``len`` and the character
offsets are code points; ``morph`` is ``str(token.morph)`` and ``has_morph`` tells an unset
analysis from the empty one (``"_"``, ``spacy/morphology.pyx:24-26``); ``sent_start`` is
``TokenC.sent_start`` (1, -1 or 0); ``head`` is absolute. These are every attribute Presidio's
``SpacyNlpEngine`` reads (lemmas, ``idx``, ``is_stop``, ``is_punct``, ``doc.ents``) plus the
tags, POS, morphology and parse that produce them.

``--in-house`` documents are written for these tests (no third-party text): RF-S2's in-house
strings plus sentences that exercise every attribute-ruler pattern kind (TAG, LOWER, DEP,
IS_SPACE, IN / NOT_IN, REGEX, two-token patterns with an index) and the rule lemmatizer's paths.
Dataset documents (Earnings-21, CC BY-SA; AMI; Karpathy) are dumped outside git only.

CPU only; reads the installed package; no network.
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from typing import Any

COLUMNS = (
    'idx',
    'len',
    'spacy',
    'tag',
    'pos',
    'morph',
    'has_morph',
    'lemma',
    'head',
    'dep',
    'sent_start',
    'is_stop',
    'is_punct',
)

# Written for these tests. Each line targets attribute-ruler patterns or lemmatizer paths of
# en_core_web_sm 3.8.0 (attribute_ruler/patterns, lemmatizer/lookups/lookups.bin).
RULER_DOCS = [
    # Pronoun case from DEP (nsubj vs dobj / pobj) for "i", "you", "it".
    ('ruler-case-1', 'I told you that it works, and you gave it to me before I left.'),
    ('ruler-case-2', 'You can call it whatever you like; it reminds me of you and I.'),
    ('ruler-case-3', 'Between you and me, I think it was sent to you by it.'),
    # aux / auxpass to AUX, do / have as main verbs, expletive "there is".
    ('ruler-aux-1', 'We have been told that the report was written by the team.'),
    ('ruler-aux-2', 'They did the work, and we have three plants that do it well.'),
    ('ruler-aux-3', 'There is a reason, and there were many questions; there are more.'),
    ('ruler-aux-4', 'Does she have a plan? He had one, but he did not share it.'),
    # IN as mark (SCONJ), DT / WDT that are not det (PRON), CC "but" as advmod.
    ('ruler-sconj-1', 'If revenue grows, we will hire because the demand is there.'),
    ('ruler-pron-1', 'That is the plan which we chose, and this is what all of them want.'),
    ('ruler-but-1', 'We sold all but two of the units, and there were but a few left.'),
    # Two-token patterns with an index, and REGEX on LOWER.
    ('ruler-contr-1', "I'm gonna call, and you gotta answer; let's go."),
    ('ruler-contr-2', "C'mon, y'all ain't seen nothin' yet, and it isn't over."),
    ('ruler-contr-3', "Y'all are gonna love it. Ya'll? Nuthin' ain't free, he gets it and got it."),
    ('ruler-contr-4', "We got ta go. Let 's see. She is n't sure. It ai n't so."),
    # Whitespace tokens (IS_SPACE patterns, _SP tags).
    ('ruler-space-1', 'First line.\n\nSecond line,  with two spaces.\n   Third\tline.'),
    ('ruler-space-2', '   Leading spaces and trailing ones.   '),
    ('ruler-space-3', 'One\n\n\ntwo \n three\n'),
    # Lemmatizer: plurals, verb forms, comparatives, adverbs, exceptions, proper nouns, numbers,
    # punctuation rules (curly quotes), non-alphabetic forms.
    ('lemma-noun-1', 'The wolves chased the geese past the churches and the boxes of knives.'),
    ('lemma-verb-1', 'She was running, he ran, they had begun, and we are writing it down.'),
    ('lemma-adj-1', 'This is the biggest, better and happiest result, larger than the earliest.'),
    ('lemma-adv-1', 'He spoke more quickly and earlier, and she arrived best prepared.'),
    ('lemma-propn-1', 'Acme Widgets sold Widgets to the Smiths in Springfield on Mondays.'),
    ('lemma-num-1', 'We shipped 1,200 units, 3.5 percent more, in the 2nd and 3rd quarters.'),
    ('lemma-punct-1', '“Quoted,” she said. ‘Single’ quotes — and dashes - too.'),
    ('lemma-mixed-1', 'The co-founders re-evaluated the A.I.-driven roll-outs in 2024-25.'),
    ('lemma-mixed-2', 'E-mails, URLs like https://example.com/a?b=1 and #tags were counted.'),
    ('lemma-mixed-3', 'Cafés and naïve résumés are fine; ÉTUDES are too.'),
    ('lemma-mixed-4', 'Running? Ran! Runs... RUNNING; runner-ups and passers-by.'),
    # Several sentences and entities, for sentence starts and spans in characters.
    (
        'pipeline-ents-1',
        'On March 3, 2025, Jane Doe of Northwind Traders met Bob in Oslo. '
        'They agreed to spend $4.5 million by the third quarter.',
    ),
    ('pipeline-ents-2', 'Mr. Smith arrived at 9 a.m. from the U.K. and left for Tokyo at noon.'),
    ('pipeline-empty-1', ''),
    ('pipeline-space-only-1', ' \n '),
]


def _sibling_module(name: str) -> Any:
    """Import a module beside this file (``python -I`` leaves the script's directory off sys.path)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f'{name}.py'))
    if spec is None or spec.loader is None:
        raise ImportError(name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def in_house_docs() -> list[dict[str, str]]:
    """RF-S2's in-house strings, then the ruler and lemmatizer strings above."""
    nn_docs = _sibling_module('dump_nn').IN_HOUSE_DOCS
    return [{'id': i, 'text': t} for i, t in [*nn_docs, *RULER_DOCS]]


def _read_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding='utf-8') as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def _provenance() -> dict[str, str]:
    import spacy

    return {
        'python': sys.version.split()[0],
        'unidata_version': unicodedata.unidata_version,
        'spacy': spacy.__version__,
        'model': 'en_core_web_sm-3.8.0',
    }


def run_doc(nlp: Any, text: str) -> tuple[Any, dict[str, list[Any]]]:
    """``Language.__call__`` with the attribute ruler's input recorded."""
    doc = nlp.make_doc(text)
    seen: dict[str, list[Any]] = {}
    for name, proc in nlp.pipeline:
        if name == 'attribute_ruler':
            seen = {
                'tags': [t.tag_ for t in doc],
                'heads': [t.head.i for t in doc],
                'deps': [t.dep_ for t in doc],
            }
        doc = proc(doc)
    if not seen:
        raise SystemExit('the pipeline has no attribute_ruler')
    return doc, seen


def sent_start(token: Any) -> int:
    """``TokenC.sent_start``: 1, -1, or 0 when unset (``Token.is_sent_start`` is then None)."""
    value = token.is_sent_start
    return 0 if value is None else (1 if value else -1)


def doc_row(doc_id: str, text: str, doc: Any, seen: dict[str, list[Any]]) -> dict[str, Any]:
    """Build the oracle row for one document: its tokens, entities and the sentence data."""
    tokens = [
        [
            t.idx,
            len(t.text),
            int(bool(t.whitespace_)),
            t.tag_,
            t.pos_,
            str(t.morph),
            bool(t.has_morph()),
            t.lemma_,
            t.head.i,
            t.dep_,
            sent_start(t),
            bool(t.is_stop),
            bool(t.is_punct),
        ]
        for t in doc
    ]
    ents = [[e.start, e.end, e.label_, e.start_char, e.end_char] for e in doc.ents]
    return {'id': doc_id, 'text': text, 'nn': seen, 'tokens': tokens, 'ents': ents}


def main() -> int:
    """Run the spaCy pipeline over the chosen inputs and write the oracle rows."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--in-house', action='store_true', help='the committed in-house strings')
    source.add_argument('--inputs', type=Path, help='JSONL of {"id", "text"}')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()

    import spacy

    nlp = spacy.load('en_core_web_sm')
    docs = in_house_docs() if args.in_house else list(_read_jsonl(args.inputs))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    header = {
        'provenance': _provenance(),
        'inputs': 'in-house' if args.in_house else args.inputs.name,
        'pipeline': nlp.pipe_names,
        'columns': list(COLUMNS),
    }
    with args.out.open('w', encoding='utf-8') as handle:
        handle.write(json.dumps(header, separators=(',', ':')) + '\n')
        for doc_in in docs:
            doc, seen = run_doc(nlp, doc_in['text'])
            row = doc_row(doc_in['id'], doc_in['text'], doc, seen)
            handle.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')
    print(f'wrote {len(docs)} documents to {args.out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
