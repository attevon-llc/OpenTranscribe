"""Earnings-21 transcripts as parity inputs: speaker turns with code-point entity spans.

An ``.nlp`` file is a pipe-separated token table (README of revdotcom/speech-datasets,
``earnings21/README.md`` section "nlp Files"): ``token|speaker|ts|endTs|punctuation|case|tags|wer_tags``.
The ``wer_tags`` column lists the ids of every entity a token belongs to and the sidecar
``wer_tags/<id>.wer_tag.json`` maps an id to its class. This module cuts a transcript into speaker
turns (the unit the app's redaction pass sees), joins ``token + punctuation`` with single spaces, and
projects each entity to **code-point** offsets into that text. Python ``str`` indexes are code
points; Rust ``&str`` indexes are bytes, so the offsets are the cross-language contract and the
inputs carry non-ASCII text on purpose (see the PII set).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from parity_common import load_json

_ID = re.compile(r'\d+')
HEADER = ['token', 'speaker', 'ts', 'endTs', 'punctuation', 'case', 'tags', 'wer_tags']


@dataclass
class Turn:
    """One speaker turn: its text, the token offsets and the entity runs inside it."""

    speaker: str
    parts: list[str] = field(default_factory=list)
    tokens: list[dict[str, Any]] = field(default_factory=list)
    entity_ids: list[tuple[str, int]] = field(default_factory=list)  # (id, token index)
    length: int = 0

    def add(self, token: str, punctuation: str, ids: list[str]) -> None:
        """Append a token and its punctuation, recording its character span and entity ids."""
        if self.parts:
            self.length += 1  # the joining space
        start = self.length
        self.parts.append(token + punctuation)
        self.length += len(token) + len(punctuation)
        self.tokens.append({'start': start, 'end': start + len(token)})
        self.entity_ids.extend((i, len(self.tokens) - 1) for i in ids)

    @property
    def text(self) -> str:
        """The joined text of all parts, separated by single spaces."""
        return ' '.join(self.parts)


def read_rows(path: Path) -> Iterator[list[str]]:
    """Rows of an ``.nlp`` file; a malformed row is an error, never skipped."""
    lines = path.read_text(encoding='utf-8').split('\n')
    if lines[0].split('|') != HEADER:
        raise ValueError(f'{path}: unexpected header {lines[0]!r}')
    for number, line in enumerate(lines[1:], start=2):
        if not line:
            continue
        row = line.split('|')
        if len(row) != len(HEADER):
            raise ValueError(f'{path}:{number}: {len(row)} columns, expected {len(HEADER)}')
        yield row


def entity_runs(turn: Turn, classes: dict[str, str]) -> list[dict[str, Any]]:
    """Entity spans of one turn: each id's contiguous token runs, as code-point ``[start, end)``."""
    by_id: dict[str, list[int]] = {}
    for entity_id, index in turn.entity_ids:
        by_id.setdefault(entity_id, []).append(index)
    spans = []
    for entity_id, indexes in by_id.items():
        label = classes.get(entity_id)
        if label is None:
            # One id of the whole corpus (1057) is in a wer_tags column and not in its sidecar;
            # the ``tags`` column is no substitute (its ids >= 1000 are FALLBACK markers that reuse
            # sidecar ids), so an entity without a sidecar class is not an entity.
            continue
        run = [indexes[0]]
        for index in [*indexes[1:], None]:
            if index is not None and index == run[-1] + 1:
                run.append(index)
                continue
            spans.append(
                {
                    'id': int(entity_id),
                    'label': label,
                    'start': turn.tokens[run[0]]['start'],
                    'end': turn.tokens[run[-1]]['end'],
                }
            )
            run = [index] if index is not None else []
    return sorted(spans, key=lambda s: (s['start'], s['end'], s['id']))


def load_turns(nlp: Path, wer_tags: Path) -> list[dict[str, Any]]:
    """The transcript's speaker turns as ``{idx, speaker, text, entities}`` (JSON-ready)."""
    classes = {k: v['entity_type'] for k, v in load_json(wer_tags).items()}
    turns: list[Turn] = []
    for token, speaker, _ts, _end, punctuation, _case, _tags, wer in read_rows(nlp):
        if not turns or turns[-1].speaker != speaker:
            turns.append(Turn(speaker))
        turns[-1].add(token, punctuation, _ID.findall(wer))
    out = []
    for idx, turn in enumerate(turns):
        text = turn.text
        spans = entity_runs(turn, classes)
        for span in spans:
            span['text'] = text[span['start'] : span['end']]
        out.append({'idx': idx, 'speaker': turn.speaker, 'text': text, 'entities': spans})
    return out
