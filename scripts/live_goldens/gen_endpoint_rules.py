#!/usr/bin/env python3
"""Write the P3 golden: sherpa-onnx's three endpoint rules over a grid of utterances.

sherpa-onnx is C++ and nothing here compiles it. The golden is therefore a transcription, kept
honest in two ways: the default thresholds are **read out of** the pinned ``endpoint.h`` (the
``rule1{false, 2.4, 0}, rule2{true, 1.2, 0}, rule3{false, 0, 20}`` initialiser), so a changed pin
changes them, and the predicate below is ``RuleActivated`` / ``Endpoint::IsEndpoint`` of the pinned
``endpoint.cc`` (lines 15-28 and 76-94) one for one, in the C++ arithmetic: ``float`` (IEEE single)
products and comparisons, ``contain_nonsilence = utterance_length > trailing_silence``.

Each row is ``[utterance_frames, trailing_silence_frames, [rules that activate], first_rule]``;
``IsEndpoint`` is true when any rule activates and the first one is what a caller reports. Rows go
through the frame arithmetic of ``IsEndpoint`` (``frames * frame_shift``, both ``float``), so the
boundary rows (2.4 s, 1.2 s, 20 s exactly) test the float comparison and not a decimal one.

    backend/venv/bin/python scripts/live_goldens/gen_endpoint_rules.py [--check]
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import golden_io
import numpy as np
import refs

OUT = refs.REPO / 'engine' / 'crates' / 'ot-engine-vad' / 'tests' / 'fixtures' / 'live'
HEADER = 'sherpa-onnx/csrc/endpoint.h'
FRAME_SHIFT_S = 0.01
INIT = re.compile(
    r'rule1\{(?P<m1>true|false),\s*(?P<s1>[\d.]+),\s*(?P<u1>[\d.]+)\},\s*'
    r'rule2\{(?P<m2>true|false),\s*(?P<s2>[\d.]+),\s*(?P<u2>[\d.]+)\},\s*'
    r'rule3\{(?P<m3>true|false),\s*(?P<s3>[\d.]+),\s*(?P<u3>[\d.]+)\}'
)
F32 = np.float32
COMMAND = 'backend/venv/bin/python scripts/live_goldens/gen_endpoint_rules.py'
COMMENT = re.compile(
    r'rule1 times out after ([\d.]+) seconds.*?rule2 times out after ([\d.]+) seconds.*?'
    r'rule3 times out after the utterance is ([\d.]+) seconds',
    re.S,
)


def defaults(header: Path) -> list[dict[str, Any]]:
    """Reads the three default rules out of ``EndpointConfig()``'s initialiser in ``endpoint.h``."""
    m = INIT.search(header.read_text(encoding='utf-8'))
    if m is None:
        raise refs.RefError(f'{header}: the EndpointConfig() initialiser is not where it was')
    rules = [
        {
            'must_contain_nonsilence': m[f'm{i}'] == 'true',
            'min_trailing_silence': float(m[f's{i}']),
            'min_utterance_length': float(m[f'u{i}']),
        }
        for i in (1, 2, 3)
    ]
    # The header also states the three numbers in prose; the two statements must agree.
    said = COMMENT.search(header.read_text(encoding='utf-8'))
    stated = [
        rules[0]['min_trailing_silence'],
        rules[1]['min_trailing_silence'],
        rules[2]['min_utterance_length'],
    ]
    if said is None or [float(x) for x in said.groups()] != stated:
        raise refs.RefError(f'{header}: the rule defaults and the comment describing them disagree')
    return rules


def rule_activated(rule: dict[str, Any], trailing: Any, utterance: Any) -> bool:
    """``RuleActivated`` of ``endpoint.cc`` lines 15-28, in float32."""
    contain_nonsilence = utterance > trailing
    return bool(
        (contain_nonsilence or not rule['must_contain_nonsilence'])
        and trailing >= F32(rule['min_trailing_silence'])
        and utterance >= F32(rule['min_utterance_length'])
    )


def is_endpoint(
    rules: list[dict[str, Any]], utterance_frames: int, trailing_frames: int
) -> list[int]:
    """The rules (1-based) that activate; ``Endpoint::IsEndpoint`` is "any", the first is reported."""
    utterance = F32(utterance_frames) * F32(FRAME_SHIFT_S)
    trailing = F32(trailing_frames) * F32(FRAME_SHIFT_S)
    return [i + 1 for i, r in enumerate(rules) if rule_activated(r, trailing, utterance)]


def with_rule2(rules: list[dict[str, Any]], seconds: float) -> list[dict[str, Any]]:
    """The defaults with rule 2's trailing silence replaced (the live engines' own values)."""
    out = [dict(r) for r in rules]
    out[1]['min_trailing_silence'] = seconds
    return out


def grid(rules: list[dict[str, Any]]) -> list[list[Any]]:
    """Rows over utterance lengths and trailing silences, trailing never longer than the utterance."""
    utterance = [0, 1, 32, 33, 100, 119, 120, 121, 239, 240, 241, 600, 1999, 2000, 2001, 3000]
    trailing = [0, 1, 31, 32, 33, 59, 60, 61, 100, 119, 120, 121, 239, 240, 241, 2000]
    rows = []
    for u in utterance:
        for t in trailing:
            if t > u:
                continue
            fired = is_endpoint(rules, u, t)
            rows.append([u, t, fired, fired[0] if fired else 0])
    return rows


def build(refs_dir: Path) -> dict[str, dict[str, Any]]:
    """Returns the golden documents, keyed by file name."""
    golden_io.deterministic()
    root = refs.reference_root('sherpa_onnx', refs_dir)
    base = defaults(root / HEADER)
    configs = {
        'sherpa_defaults': base,
        'rule2_0_32': with_rule2(base, 0.32),
        'rule2_0_6': with_rule2(base, 0.6),
    }
    doc = {
        'schema': 'ot-live-golden-endpoint-rules/v1',
        **refs.provenance(['sherpa_onnx'], Path(__file__).resolve(), COMMAND, {}),
        'frame_shift_s': FRAME_SHIFT_S,
        'row': '[utterance_frames, trailing_silence_frames, [activated rules, 1-based], first or 0]',
        'configs': {name: {'rules': rules, 'rows': grid(rules)} for name, rules in configs.items()},
    }
    return {'endpoint_rules.json': doc}


def main(argv: list[str] | None = None) -> int:
    """Generates or checks the golden; returns the exit code."""
    args = golden_io.parser(__doc__ or '', OUT).parse_args(argv)
    try:
        docs = build(args.refs_dir)
    except refs.RefError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    return golden_io.finish(docs, args.out, args.check, COMMAND)


if __name__ == '__main__':
    sys.exit(main())
