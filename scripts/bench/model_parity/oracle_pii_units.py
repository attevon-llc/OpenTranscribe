"""The text units the PII oracles analyse, and the serialisation of Presidio results.

Units follow the app: every speaker turn is cut into 2,000-character chunks
(v0.7.0's ``v070_analyzer.MAX_CHARS``, now ``pii_oracle/v070_analyzer.MAX_CHARS``), each analysed alone, and offsets are relative to the chunk. The sets
(plan 5.2): ``pii300`` (the in-house sentences, one chunk each), ``e21`` (all 44 Earnings-21
transcripts), ``e21_5``, ``b3`` (Karpathy, ES2004a, IS1009a turns) and ``nemo500``.
"""

from __future__ import annotations

from typing import Any

import oracle_common as oc

ALL_SETS = ('pii300', 'e21', 'b3', 'nemo500')
GLINER_SETS = ('pii300', 'e21_5')


def set_units(name: str) -> tuple[list[Any], list[dict[str, str]]]:
    """``(input paths, [{id, text}])`` of one set, before chunking."""
    if name == 'pii300':
        path = oc.FIXTURES_DIR / 'pii_synthetic.json'
        return [path], [{'id': s['id'], 'text': s['text']} for s in oc.load_json(path)['sentences']]
    if name == 'nemo500':
        paths = oc.read_inputs('nemo500.json')
        docs = oc.load_json(paths[0])['documents']
        return paths, [{'id': f'nemo-{d["uid"]}', 'text': d['text']} for d in docs]
    if name == 'b3':
        paths = oc.read_inputs('b3/*.json')
        return paths, [u for u in oc.turn_texts([]) if u['id'].startswith('b3-')]
    ids = oc.load_json(oc.read_inputs('e21_5.json')[0])['ids'] if name == 'e21_5' else None
    paths = (
        oc.read_inputs('e21_5.json', 'e21/*.json')
        if name == 'e21_5'
        else oc.read_inputs('e21/*.json')
    )
    units: list[dict[str, str]] = []
    for path in paths:
        if path.parent.name != 'e21' or (ids is not None and path.stem not in ids):
            continue
        units.extend(
            {'id': f'e21-{path.stem}#{turn["idx"]}', 'text': turn['text']}
            for turn in oc.load_json(path)['turns']
        )
    return paths, units


def result_row(result: Any) -> list[Any]:
    """``[entity_type, start, end, score, recognizer]`` of one ``RecognizerResult``."""
    meta = result.recognition_metadata or {}
    return [
        result.entity_type,
        result.start,
        result.end,
        float(result.score),
        meta.get('recognizer_name'),
    ]
