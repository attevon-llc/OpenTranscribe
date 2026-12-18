"""Python spaCy oracle for ot-spacy's package loader, vocabulary and tokenizer (plan §4.3, §5.2).

    PY="env CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 backend/venv/bin/python -I"
    $PY scripts/bench/spacy_oracle/dump_tokens.py hash-vectors  --out FILE
    $PY scripts/bench/spacy_oracle/dump_tokens.py package-facts --out FILE
    $PY scripts/bench/spacy_oracle/dump_tokens.py inputs   --earnings21 DIR --ami DIR --karpathy FILE --out DIR
    $PY scripts/bench/spacy_oracle/dump_tokens.py tok-adv  --out FILE
    $PY scripts/bench/spacy_oracle/dump_tokens.py tok-e21  --earnings21 DIR --out FILE
    $PY scripts/bench/spacy_oracle/dump_tokens.py dump     --inputs FILE --out FILE [--compact]

``inputs`` writes ``e21.jsonl`` (Earnings-21: every speaker turn of the 44 ``nlp_references``
transcripts, tokens joined by one space with their punctuation attached, plus each whole
transcript with turns joined by newlines) and ``b3.jsonl`` (baseline-3: AMI ES2004a and IS1009a,
one document per reference line and one whole file each; Karpathy, one per speaker turn and one
whole file). Each line is ``{"id", "text"}``; RF-A's set builder may replace these inputs, the dump
reads any file of that shape.

``tok-adv`` builds TOK-ADV, 10,000 seeded adversarial strings, all in-house or generated (no
dataset text, so it is committed): sentences, URLs, emails, numbers with units, every tokenizer
exception in context, emoji, CJK and other scripts, combining marks, hyphenation, quotes,
whitespace runs, long shapes and fuzz. ``tok-e21`` builds TOK-E21W, 2,500 seeded windows of
Earnings-21 text (CC BY-SA 4.0): never committed, it lives under the git-ignored
``benchmark/model_parity/spacy/`` with only its sha256 manifest committed.

``dump`` runs ``nlp.make_doc`` (the tokenizer of ``spacy.load("en_core_web_sm")``, as Presidio
loads it) over every input. Full mode writes a header line and, per document, every token as
``[idx, length, spacy, then the ids and strings of the attributes in COLUMNS]`` (idx and length in
code points). ``--compact`` (the committed goldens) writes token boundaries and, per attribute,
the first 8 hex digits of the sha256 of ``doc.to_array(attr)`` as little-endian uint64: the exact
ids the models read, small enough to commit.

CPU only; reads the installed package; no network.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import random
import sys
import unicodedata
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any


class SeededRandom(random.Random):
    """Seeded generator for reproducible fixtures; never used for secrets."""


# Attributes the tok2vec layers and Presidio read (plan §4.2 item 3), in dump order.
DIGEST_ATTRS = (
    'ORTH',
    'LOWER',
    'NORM',
    'PREFIX',
    'SUFFIX',
    'SHAPE',
    'IS_SPACE',
    'SPACY',
    'IS_PUNCT',
    'IS_STOP',
    'LIKE_NUM',
)
COLUMNS = (
    'idx',
    'len',
    'spacy',
    'orth',
    'lower',
    'norm',
    'prefix',
    'suffix',
    'shape',
    'is_space',
    'is_punct',
    'is_stop',
    'like_num',
    'lower_',
    'norm_',
    'prefix_',
    'suffix_',
    'shape_',
)


def _load_nlp() -> Any:
    import spacy

    return spacy.load('en_core_web_sm')


def _provenance() -> dict[str, str]:
    import spacy

    return {
        'python': sys.version.split()[0],
        'unidata_version': unicodedata.unidata_version,
        'spacy': spacy.__version__,
        'model': 'en_core_web_sm-3.8.0',
    }


def _read_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    with path.open(encoding='utf-8') as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8') as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')


def cmd_hash_vectors(args: argparse.Namespace) -> int:
    """Write the spaCy string hashes and ids of a seeded string set."""
    from spacy.strings import get_string_id
    from spacy.symbols import NAMES

    # ``hash_string`` is exported at runtime but missing from spaCy's type stubs.
    hash_string: Callable[[str], int] = importlib.import_module('spacy.strings').hash_string
    rng = SeededRandom(20261205)
    pool = "abcXYZ019 .,'’-_é漢字😀́\n\tß"
    strings: list[str] = ['', 'a', 'apple', 'NOUN', 'nsubj', 'case', 'PERSON', 'ORTH']
    strings += list(NAMES[1:40])
    for length in range(40):
        strings.append(''.join(rng.choice(pool) for _ in range(length)))
    while len(strings) < 1000:
        strings.append(''.join(rng.choice(pool) for _ in range(rng.randint(1, 64))))
    rows = [{'s': s, 'hash': hash_string(s), 'id': get_string_id(s)} for s in strings]
    _write_jsonl(args.out, rows)
    print(f'wrote {len(rows)} hash vectors to {args.out}')
    return 0


def cmd_package_facts(args: argparse.Namespace) -> int:
    """Write facts about the installed English model package (strings, tokenizer rules)."""
    import en_core_web_sm
    import srsly
    from spacy.strings import StringStore

    root = Path(en_core_web_sm.__file__).parent / 'en_core_web_sm-3.8.0'
    store = StringStore().from_disk(root / 'vocab' / 'strings.json')
    tokenizer = srsly.msgpack_loads((root / 'tokenizer').read_bytes())
    lookups = srsly.msgpack_loads((root / 'vocab' / 'lookups.bin').read_bytes())
    # `sha256sum` lines rather than a path->digest map: a digest keyed by "tokenizer" reads as
    # an API key to the secret scanner, and these lines check with `sha256sum -c` as they are.
    files = sorted(
        f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(root)}'
        for p in root.rglob('*')
        if p.is_file()
    )
    facts = {
        'provenance': _provenance(),
        'strings_json_entries': len(srsly.read_json(root / 'vocab' / 'strings.json')),
        'string_store_len': len(store),
        'tokenizer_exceptions': len(tokenizer['exceptions']),
        'lexeme_norm_entries': len(lookups['lexeme_norm']),
        'files_sha256sum': files,
    }
    args.out.write_text(json.dumps(facts, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
    print(f'wrote {args.out}')
    return 0


def _earnings21_turns(path: Path) -> list[str]:
    turns: list[str] = []
    words: list[str] = []
    speaker = None
    with path.open(encoding='utf-8') as handle:
        next(handle)
        for line in handle:
            fields = line.rstrip('\n').split('|')
            if len(fields) < 5:
                continue
            token, spk, punct = fields[0], fields[1], fields[4]
            if speaker is not None and spk != speaker and words:
                turns.append(' '.join(words))
                words = []
            speaker = spk
            words.append(token + punct)
    if words:
        turns.append(' '.join(words))
    return turns


def earnings21_docs(root: Path) -> list[dict[str, Any]]:
    """Return the Earnings-21 turns and the joined whole transcript of each file as documents."""
    docs: list[dict[str, Any]] = []
    for path in sorted((root / 'transcripts' / 'nlp_references').glob('*.nlp')):
        turns = _earnings21_turns(path)
        docs += [{'id': f'e21/{path.stem}/{i}', 'text': t} for i, t in enumerate(turns)]
        docs.append({'id': f'e21/{path.stem}/whole', 'text': '\n'.join(turns)})
    return docs


def baseline3_docs(ami: Path, karpathy: Path) -> list[dict[str, Any]]:
    """Return the Baseline-3 documents built from the AMI meetings and the Karpathy transcript."""
    docs: list[dict[str, Any]] = []
    for meeting in ('ES2004a', 'IS1009a'):
        lines = []
        for raw in (ami / f'{meeting}.txt').read_text(encoding='utf-8').splitlines():
            _, _, text = raw.partition(': ')
            if text:
                lines.append(text)
        docs += [{'id': f'b3/{meeting}/{i}', 'text': t} for i, t in enumerate(lines)]
        docs.append({'id': f'b3/{meeting}/whole', 'text': '\n'.join(lines)})
    words = json.loads(karpathy.read_text(encoding='utf-8'))
    turns: list[str] = []
    current: list[str] = []
    speaker = None
    for word in words:
        if speaker is not None and word['speaker'] != speaker and current:
            turns.append(''.join(current).strip())
            current = []
        speaker = word['speaker']
        current.append(word['word'])
    if current:
        turns.append(''.join(current).strip())
    docs += [{'id': f'b3/karpathy/{i}', 'text': t} for i, t in enumerate(turns)]
    docs.append({'id': 'b3/karpathy/whole', 'text': '\n'.join(turns)})
    return docs


def cmd_inputs(args: argparse.Namespace) -> int:
    """Write the Earnings-21 and Baseline-3 input JSONL files."""
    _write_jsonl(args.out / 'e21.jsonl', earnings21_docs(args.earnings21))
    _write_jsonl(args.out / 'b3.jsonl', baseline3_docs(args.ami, args.karpathy))
    print(f'wrote e21.jsonl and b3.jsonl to {args.out}')
    return 0


def _sibling_module(name: str) -> Any:
    """Import a module beside this file (``python -I`` leaves the script's directory off sys.path)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f'{name}.py'))
    if spec is None or spec.loader is None:
        raise ImportError(name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def cmd_tok_adv(args: argparse.Namespace) -> int:
    """Write the adversarial tokenizer strings built from the tokenizer exception rules."""
    build_tok_adv = _sibling_module('tok_adv').build_tok_adv
    nlp = _load_nlp()
    strings = build_tok_adv(sorted(nlp.tokenizer.rules), seed=args.seed, total=args.total)
    _write_jsonl(args.out, [{'id': sid, 'text': text} for sid, text in strings])
    print(f'wrote {len(strings)} TOK-ADV strings to {args.out}')
    return 0


def cmd_tok_e21(args: argparse.Namespace) -> int:
    """Write the Earnings-21 window strings used to compare tokenization."""
    build_e21_windows = _sibling_module('tok_adv').build_e21_windows
    texts = [d['text'] for d in earnings21_docs(args.earnings21) if not d['id'].endswith('/whole')]
    windows = build_e21_windows(texts, seed=args.seed, count=args.count)
    _write_jsonl(args.out, [{'id': wid, 'text': text} for wid, text in windows])
    print(f'wrote {len(windows)} TOK-E21W strings to {args.out}')
    return 0


def _digest(values: Any) -> str:
    return hashlib.sha256(values.astype('<u8').tobytes()).hexdigest()[:8]


def _token_row(tok: Any) -> list[Any]:
    return [
        tok.idx,
        len(tok.text),
        int(bool(tok.whitespace_)),
        tok.orth,
        tok.lower,
        tok.norm,
        tok.prefix,
        tok.suffix,
        tok.shape,
        int(tok.is_space),
        int(tok.is_punct),
        int(tok.is_stop),
        int(tok.like_num),
        tok.lower_,
        tok.norm_,
        tok.prefix_,
        tok.suffix_,
        tok.shape_,
    ]


def cmd_dump(args: argparse.Namespace) -> int:
    """Dump the per-token attribute digests of every input document."""
    import spacy.attrs

    nlp = _load_nlp()
    attr_ids = [getattr(spacy.attrs, name) for name in DIGEST_ATTRS]
    rows: list[dict[str, Any]] = []
    header: dict[str, Any] = {'provenance': _provenance(), 'inputs': args.inputs.name}
    if args.compact:
        header['digest_attrs'] = list(DIGEST_ATTRS)
    else:
        header['columns'] = list(COLUMNS)
    rows.append(header)
    for doc_in in _read_jsonl(args.inputs):
        doc = nlp.make_doc(doc_in['text'])
        if args.compact:
            array = doc.to_array(attr_ids).reshape(len(doc), len(attr_ids))
            digests = {name: _digest(array[:, i]) for i, name in enumerate(DIGEST_ATTRS)}
            bounds = [[t.idx, len(t.text), int(bool(t.whitespace_))] for t in doc]
            rows.append({'id': doc_in['id'], 'tokens': bounds, 'd': digests})
        else:
            tokens = [_token_row(t) for t in doc]
            rows.append({'id': doc_in['id'], 'text': doc_in['text'], 'tokens': tokens})
    _write_jsonl(args.out, rows)
    print(f'wrote {len(rows) - 1} documents to {args.out}')
    return 0


def main() -> int:
    """Dispatch the subcommands that write the token oracle inputs and outputs."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('hash-vectors', help='1,000 strings with hash_string and get_string_id')
    p.add_argument('--out', type=Path, required=True)
    p = sub.add_parser(
        'package-facts', help='file sha256s and table sizes of the installed package'
    )
    p.add_argument('--out', type=Path, required=True)
    p = sub.add_parser('inputs', help='E21 and B3 documents as JSONL')
    p.add_argument(
        '--earnings21', type=Path, required=True, help='earnings21/ of revdotcom/speech-datasets'
    )
    p.add_argument(
        '--ami', type=Path, required=True, help='AMI references/ with ES2004a.txt, IS1009a.txt'
    )
    p.add_argument('--karpathy', type=Path, required=True, help='Karpathy reference.words.json')
    p.add_argument('--out', type=Path, required=True)
    p = sub.add_parser('tok-adv', help='build the TOK-ADV adversarial strings')
    p.add_argument('--seed', type=int, default=20261205)
    p.add_argument('--total', type=int, default=10000)
    p.add_argument('--out', type=Path, required=True)
    p = sub.add_parser('tok-e21', help='build TOK-E21W, Earnings-21 windows (never committed)')
    p.add_argument('--earnings21', type=Path, required=True)
    p.add_argument('--seed', type=int, default=20261205)
    p.add_argument('--count', type=int, default=2500)
    p.add_argument('--out', type=Path, required=True)
    p = sub.add_parser('dump', help='tokenize JSONL inputs and write the token tables')
    p.add_argument('--inputs', type=Path, required=True)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--compact', action='store_true', help='boundaries plus per-attribute digests')
    args = parser.parse_args()
    handlers = {
        'hash-vectors': cmd_hash_vectors,
        'package-facts': cmd_package_facts,
        'inputs': cmd_inputs,
        'tok-adv': cmd_tok_adv,
        'tok-e21': cmd_tok_e21,
        'dump': cmd_dump,
    }
    return handlers[args.cmd](args)


if __name__ == '__main__':
    raise SystemExit(main())
