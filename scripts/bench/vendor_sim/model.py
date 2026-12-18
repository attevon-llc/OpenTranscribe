"""The simulated vendor timeline (``ot-vendor-timeline/v1``): who spoke when, as a vendor gives it.

A participant is what a meeting platform calls a tile. ``members`` names the people whose voices
are really behind it: one for a normal participant, several for a shared device (the ``room``
recipe); the scorer uses it as the truth of the multi-voice check and nothing downstream sees it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from parity.schema import VENDOR_TIMELINE_SCHEMA, SchemaError

from vendor_sim import spans as sp
from vendor_sim.spans import Span


@dataclass(frozen=True, slots=True)
class Participant:
    """One simulated vendor participant: the members behind it and the turns it speaks."""

    id: str  # global participant id of the first member, e.g. ``ami:FEE013``
    members: tuple[str, ...]
    turns: tuple[Span, ...]

    @property
    def speech_s(self) -> float:
        """Return the total speech duration of the participant in seconds."""
        return cast(float, sp.length(self.turns))


@dataclass(frozen=True, slots=True)
class Timeline:
    """A simulated vendor timeline of one recording under one recipe."""

    recording_id: str
    dataset: str
    duration_s: float
    recipe: str
    seed: int
    reference_rttm_sha256: str
    participants: tuple[Participant, ...]


def timeline_doc(timeline: Timeline) -> dict[str, Any]:
    """Return the JSON document of a timeline."""
    return {
        'schema': VENDOR_TIMELINE_SCHEMA,
        'recording_id': timeline.recording_id,
        'dataset': timeline.dataset,
        'duration_s': timeline.duration_s,
        'recipe': timeline.recipe,
        'seed': timeline.seed,
        'reference_rttm_sha256': timeline.reference_rttm_sha256,
        'participants': [
            {'id': p.id, 'members': list(p.members), 'turns': [[a, b] for a, b in p.turns]}
            for p in timeline.participants
        ],
    }


def _participant(raw: dict[str, Any], where: str) -> Participant:
    turns: list[Span] = []
    for i, turn in enumerate(raw['turns']):
        start, end = turn
        if not end >= start >= 0:
            raise SchemaError(f'{where}.turns[{i}]: bad span {turn!r}')
        turns.append((float(start), float(end)))
    members = tuple(raw['members'])
    if not members:
        raise SchemaError(f'{where}: a participant needs at least one member')
    return Participant(str(raw['id']), members, tuple(turns))


def parse_timeline(doc: Any) -> Timeline:
    """Validate an ``ot-vendor-timeline/v1`` document."""
    if not isinstance(doc, dict) or doc.get('schema') != VENDOR_TIMELINE_SCHEMA:
        schema = doc.get('schema') if isinstance(doc, dict) else None
        raise SchemaError(f'schema: expected {VENDOR_TIMELINE_SCHEMA!r}, got {schema!r}')
    try:
        return Timeline(
            recording_id=str(doc['recording_id']),
            dataset=str(doc['dataset']),
            duration_s=float(doc['duration_s']),
            recipe=str(doc['recipe']),
            seed=int(doc['seed']),
            reference_rttm_sha256=str(doc['reference_rttm_sha256']),
            participants=tuple(
                _participant(p, f'participants[{i}]') for i, p in enumerate(doc['participants'])
            ),
        )
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, SchemaError):
            raise
        raise SchemaError(f'timeline: {type(exc).__name__}: {exc}') from exc


def load_timeline(path: Path) -> Timeline:
    """Read and parse a timeline file, prefixing errors with its path."""
    try:
        return parse_timeline(json.loads(path.read_text(encoding='utf-8')))
    except (OSError, json.JSONDecodeError) as exc:
        raise SchemaError(f'{path}: {exc}') from exc
    except SchemaError as exc:
        raise SchemaError(f'{path}: {exc}') from exc


def dumps(doc: dict[str, Any]) -> str:
    """Canonical text: sorted keys, two-space indent, trailing newline (byte-identical reruns)."""
    return json.dumps(doc, sort_keys=True, indent=2, ensure_ascii=False) + '\n'
