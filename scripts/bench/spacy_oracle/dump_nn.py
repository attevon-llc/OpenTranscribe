r"""CPU oracle for the native spaCy model layers (RF-S2, v0.8.0 plan sections 4.3 and 11.5).

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 scripts/bench/run-in-v070.sh -I \
        scripts/bench/spacy_oracle/dump_nn.py --docs DOCS.jsonl --out DIR [--detail full|final]
    ... dump_nn.py --in-house --params --out DIR   (the committed in-house goldens)
    ... dump_nn.py --earnings21 DIR --goldens 17 --out DIR   (Earnings-21 goldens, not committed)
    ... dump_nn.py --earnings21 DIR --goldens 0 --detail final --out DIR   (every E21 turn)

Runs ``en_core_web_sm`` 3.8.0 (spaCy 3.8.18, thinc 8.3.14) and writes, per document, one
``<id>.json`` holding what ``ot-spacy-nn`` consumes and must reproduce:

* the per-token attribute arrays the two ``MultiHashEmbed`` layers hash (NORM, PREFIX, SUFFIX,
  SHAPE, SPACY, IS_SPACE as uint64), the token texts and offsets;
* ``--detail full``: each tok2vec's embed output and the output after every residual block
  (shared tok2vec and the NER's own), the tagger logits, the parser's lower ``Linear`` output and,
  for the parser and the NER, every greedy step's score vector, valid-move set and chosen move;
* ``--params``: ``params.sha256.json``, the sha256 of every parameter array spaCy loaded,
  keyed ``component/node index/name`` in ``Model.walk()`` order;
* the final annotations: tags, the arc-eager heads and labels before and after
  ``nonproj.deprojectivize``, the sentence starts the NER sees, and the entities.

Every array is little-endian float32, base64 encoded. The step trace is recomputed through the
Python step model (``ParserStepModel.predict``) and replayed through ``moves.apply_transition``;
the script fails if the replay's annotations differ from what ``nlp(text)`` produced, so a dump
never disagrees with spaCy's own C greedy loop. ``MANIFEST.sha256`` lists every file written.

Documents come from a JSONL file (``{"id": ..., "text": ...}`` per line), from the in-house
strings below (``--in-house``: the only dumps committed, under
``engine/crates/ot-spacy-nn/tests/fixtures/goldens``), or from Earnings-21 speaker turns (the
``.nlp`` rows of one speaker, tokens and their punctuation joined by single spaces). Earnings-21
text is third-party data: its dumps stay outside git (``benchmark/model_parity/spacy-nn/``) and
only their sha256 manifests are committed. CPU only; nothing is downloaded.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ATTRS = ('NORM', 'PREFIX', 'SUFFIX', 'SHAPE', 'SPACY', 'IS_SPACE')

# In-house strings (no third-party text), written for these tests: whitespace tokens and runs,
# so the NER's "no entity starts on whitespace" rule and IS_SPACE are exercised; sentences whose
# parse spaCy lifts (non-projective, so deprojectivize must re-attach a token); several
# entity types; and multi-sentence documents for the parser's sentence breaks.
IN_HOUSE_DOCS = [
    ('synthetic-ws-1', 'Revenue rose  12% in Q3 2024.\n\nJane Doe joined Acme Corp in Boston.'),
    ('synthetic-ws-2', '  Call me at 555-0100 tomorrow.\tThanks,\n Bob'),
    ('synthetic-ws-3', 'The board met on Monday , and   the CEO left for Paris on Friday .'),
    (
        'inhouse-lift-1',
        'An update was released on Tuesday that fixes the billing issue for European customers.',
    ),
    (
        'inhouse-lift-2',
        'So the number that I would point you to is the free cash flow of 120 million dollars.',
    ),
    ('inhouse-lift-3', 'Those are the costs that we want to get rid of by December.'),
    ('inhouse-lift-4', 'What are you most worried about heading into the holiday season?'),
    (
        'inhouse-lift-5',
        'Thanks, Tom. Those are the levers that I think we can pull on going forward. '
        'Next question, please.',
    ),
    (
        'inhouse-ents-1',
        'Revenue grew more in Canada this year than it did in the United States last year.',
    ),
    (
        'inhouse-ents-2',
        'A plan was approved last month to hire 200 engineers in Austin and Dublin.',
    ),
    ('inhouse-ents-3', 'A question came in from Sam Patel at Contoso Bank about the dividend.'),
    (
        'inhouse-ents-4',
        'Our guidance, which we raised in July, now assumes growth of about 8 percent. '
        'Shares rose 4% after the company said it would buy back $500 million of stock.',
    ),
    (
        'inhouse-ents-5',
        'Nobody expected the deal to close so fast, said Maria Lopez, the chief financial '
        'officer. Which of the two plants did you say would close first?',
    ),
]


def b64(array: Any) -> str:
    """Encode an array as base64 little-endian float32 bytes."""
    import numpy as np

    return base64.b64encode(np.ascontiguousarray(array, dtype='<f4').tobytes()).decode()


def earnings21_turns(root: Path) -> list[tuple[str, str]]:
    """Speaker turns of every Earnings-21 reference transcript, in file order."""
    turns: list[tuple[str, str]] = []
    for path in sorted((root / 'transcripts' / 'nlp_references').glob('*.nlp')):
        rows = path.read_text(encoding='utf-8').splitlines()[1:]
        current: list[str] = []
        speaker = None
        index = 0
        for row in rows:
            cols = row.split('|')
            if len(cols) < 5:
                continue
            if speaker is not None and cols[1] != speaker and current:
                turns.append((f'{path.stem}-{index:04d}', ' '.join(current)))
                index += 1
                current = []
            speaker = cols[1]
            current.append(cols[0] + cols[4])
        if current:
            turns.append((f'{path.stem}-{index:04d}', ' '.join(current)))
    return turns


def pick_goldens(nlp: Any, turns: list[tuple[str, str]], count: int) -> list[tuple[str, str]]:
    """Pick short turns, one per file.

    Turns whose parse needed ``deprojectivize`` (a lifted arc leaves a non-projective tree)
    come first, then those with the most entity labels.
    """
    from spacy.pipeline._parser_internals import nonproj

    scored = []
    for doc_id, text in turns:
        if not 10 <= len(text.split()) <= 32:
            continue
        doc = nlp(text)
        lifted = nonproj.is_nonproj_tree([t.head.i for t in doc])
        scored.append((not lifted, -len({ent.label_ for ent in doc.ents}), doc_id, text))
    scored.sort()
    chosen: list[tuple[str, str]] = []
    files: set[str] = set()
    for _, _, doc_id, text in scored:
        stem = doc_id.split('-')[0]
        if stem in files:
            continue
        files.add(stem)
        chosen.append((doc_id, text))
        if len(chosen) == count:
            break
    return chosen


def tok2vec_layers(t2v: Any, doc: Any) -> dict[str, str]:
    """Embed output and the output of each residual block of one Tok2Vec chain."""
    embed = t2v.get_ref('embed')
    encode = t2v.get_ref('encode')
    pad = encode.attrs['pad']
    blocks = encode.layers[0].layers
    ops = encode.ops
    xs = embed.predict([doc])
    out = {'embed': b64(xs[0])}
    flat = ops.flatten(xs, pad=pad)
    lengths = ops.asarray1i([len(x) for x in xs])
    for i, block in enumerate(blocks, start=1):
        flat = block.predict(flat)
        out[f'block{i}'] = b64(ops.unflatten(flat, lengths, pad=pad)[0])
    return out


def run_steps(pipe: Any, doc: Any, detail: bool) -> tuple[Any, list[dict[str, Any]]]:
    """Greedy-parse one doc step by step, recording what the C loop decides."""
    import numpy as np

    moves = pipe.moves
    names = [moves.get_class_name(i) for i in range(moves.n_moves)]
    step_model = pipe.model.predict([doc])
    (state,) = moves.init_batch([doc])
    steps: list[dict[str, Any]] = []
    while not state.is_final():
        scores = np.asarray(step_model.predict([state]))[0]
        valid = [i for i, name in enumerate(names) if moves.is_valid(state, name)]
        best = -1
        for i in valid:
            if best == -1 or scores[i] > scores[best]:
                best = i
        step: dict[str, Any] = {'action': best}
        if detail:
            step['valid'] = valid
            step['scores'] = b64(scores)
        steps.append(step)
        moves.apply_transition(state, names[best])
    return state, steps


def dump_doc(nlp: Any, doc_id: str, text: str, detail: bool) -> dict[str, Any]:
    """Run the reference pipeline on one text and return its neural-network trace as a record."""
    from spacy.attrs import IDS
    from spacy.pipeline._parser_internals import nonproj

    reference = nlp(text)
    doc = nlp.make_doc(text)
    rec: dict[str, Any] = {'id': doc_id, 'text': text}
    rec['tokens'] = [
        {'orth': t.text, 'idx': t.idx, 'ws': t.whitespace_, 'is_space': t.is_space} for t in doc
    ]
    arr = doc.to_array([IDS[a] for a in ATTRS])
    rec['attrs'] = {a: [int(v) for v in arr[:, i]] for i, a in enumerate(ATTRS)}

    tok2vec = nlp.get_pipe('tok2vec')
    tagger = nlp.get_pipe('tagger')
    parser = nlp.get_pipe('parser')
    ner = nlp.get_pipe('ner')
    doc = tok2vec(doc)
    if detail:
        rec['tok2vec'] = tok2vec_layers(tok2vec.model, doc)
        rec['tagger_scores'] = b64(tagger.model.predict([doc])[0])
    doc = tagger(doc)
    rec['tags'] = [t.tag_ for t in doc]

    if detail:
        lower_in = parser.model.get_ref('tok2vec').predict([doc])
        rec['parser_tokvecs'] = b64(lower_in)
    state, steps = run_steps(parser, doc, detail)
    rec['parser_steps'] = steps
    plain = doc.copy()
    parser.moves.set_annotations(state, plain)
    rec['parse_projective'] = {
        'heads': [t.head.i for t in plain],
        'deps': [t.dep_ for t in plain],
    }
    parser.moves.set_annotations(state, doc)
    nonproj.deprojectivize(doc)
    rec['heads'] = [t.head.i for t in doc]
    rec['deps'] = [t.dep_ for t in doc]
    rec['sent_starts'] = [int(v) for v in doc.to_array('SENT_START').astype('int64')]

    if detail:
        rec['ner_tok2vec'] = tok2vec_layers(ner.model.get_ref('tok2vec').layers[0], doc)
    state, steps = run_steps(ner, doc, detail)
    rec['ner_steps'] = steps
    ner.moves.set_annotations(state, doc)
    rec['ents'] = [[e.start, e.end, e.label_] for e in doc.ents]

    expected = {
        'tags': [t.tag_ for t in reference],
        'heads': [t.head.i for t in reference],
        'deps': [t.dep_ for t in reference],
        'ents': [[e.start, e.end, e.label_] for e in reference.ents],
    }
    for key, value in expected.items():
        if rec[key] != value:
            raise SystemExit(f'{doc_id}: step replay {key} differs from nlp(text)')
    return rec


def dump_params(nlp: Any, out: Path) -> None:
    """sha256 of every loaded parameter array, keyed component/node index/param."""
    import numpy as np

    hashes = {}
    for component in ('tok2vec', 'tagger', 'parser', 'ner'):
        for index, node in enumerate(nlp.get_pipe(component).model.walk()):
            for name in node.param_names:
                if node.has_param(name):
                    data = np.ascontiguousarray(node.get_param(name), dtype='<f4').tobytes()
                    key = f'{component}/{index}/{name}'
                    hashes[key] = hashlib.sha256(data).hexdigest()
    path = out / 'params.sha256.json'
    path.write_text(json.dumps(hashes, indent=1, sort_keys=True) + '\n', encoding='utf-8')


def main() -> int:
    """Dump the neural-network oracle records for the chosen documents; return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--docs', type=Path, help='JSONL with id and text per line')
    parser.add_argument('--in-house', action='store_true', help='the in-house strings')
    parser.add_argument('--earnings21', type=Path, help='earnings21 directory')
    parser.add_argument(
        '--goldens', type=int, default=17, help='Earnings-21 turns to pick; 0 = every turn'
    )
    parser.add_argument('--detail', choices=('full', 'final'), default='full')
    parser.add_argument('--params', action='store_true', help='also write params.sha256.json')
    args = parser.parse_args()

    import spacy

    nlp = spacy.load('en_core_web_sm')
    if args.in_house:
        docs = IN_HOUSE_DOCS
    elif args.docs is not None:
        lines = args.docs.read_text(encoding='utf-8').splitlines()
        docs = [(d['id'], d['text']) for d in map(json.loads, lines) if d]
    elif args.earnings21 is not None:
        turns = earnings21_turns(args.earnings21)
        docs = pick_goldens(nlp, turns, args.goldens) if args.goldens else turns
    else:
        parser.error('one of --in-house, --docs or --earnings21 is required')

    args.out.mkdir(parents=True, exist_ok=True)
    if args.params:
        dump_params(nlp, args.out)
    manifest = []
    for doc_id, text in docs:
        rec = dump_doc(nlp, doc_id, text, args.detail == 'full')
        data = json.dumps(rec, ensure_ascii=False, separators=(',', ':')).encode() + b'\n'
        path = args.out / f'{doc_id}.json'
        path.write_bytes(data)
        manifest.append(f'{hashlib.sha256(data).hexdigest()}  {path.name}')
        print(f'{doc_id}: {len(rec["tokens"])} tokens', file=sys.stderr)
    (args.out / 'MANIFEST.sha256').write_text('\n'.join(manifest) + '\n', encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
