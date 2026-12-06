"""The ``Embed`` items a vendor timeline plans (``ot-vendor-items/v1``), plan section 5.3.

Per participant one **voiceprint item**: the app's window rule (``select_windows``) over the
participant's turns as given. Up to ``probes`` **probe items**: one window each of 2-10 s, spread
evenly over the participant's talk time and taken only from speech no other participant is
credited with, so a probe is one voice unless the device itself holds several. Item ids are opaque
(``p00``, ``p00.q03``): a vendor's name never reaches the engine.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Sequence
from typing import Any

from parity._reuse import ensure_backend_importable
from parity.schema import VENDOR_ITEMS_SCHEMA

from vendor_sim import spans as sp
from vendor_sim.model import Timeline
from vendor_sim.spans import Span

SelectFn = Callable[[Sequence[tuple[str, float, float]]], dict[str, list[Span]]]
PROBES = 12
PROBE_MIN_S = 2.0
PROBE_MAX_S = 10.0
MIN_SPEECH_S = 10.0  # the minimum a stored vendor-turn voiceprint needs (plan 5.3, row E-9 sets it)


def app_select(segments: Sequence[tuple[str, float, float]]) -> dict[str, list[Span]]:
    """The app's own ``select_windows`` (group, merge, the five longest of at least 0.5 s)."""
    os.environ.setdefault('TEMP_DIR', tempfile.gettempdir())  # app settings create it on import
    ensure_backend_importable()
    from app.services.voiceprint_upgrade.embed_file import select_windows

    return select_windows(list(segments))


def probe_windows(
    clean: Sequence[Span], count: int, min_s: float = PROBE_MIN_S, max_s: float = PROBE_MAX_S
) -> list[Span]:
    """``count`` windows spread evenly over the talk time of ``clean`` stretches of ``min_s`` or more.

    A window is ``max_s`` long (or the whole stretch when shorter), centred on its target and kept
    inside its stretch; one that would overlap the previous window loses the overlap and is dropped
    when under ``min_s`` is left.
    """
    stretches = [s for s in sp.merge(clean) if s[1] - s[0] >= min_s]
    total = sum(b - a for a, b in stretches)
    if not stretches or count <= 0:
        return []
    windows: list[Span] = []
    for i in range(count):
        target = (i + 0.5) * total / count
        base = 0.0
        for a, b in stretches:
            if target <= base + (b - a):
                size = min(max_s, b - a)
                start = min(max(a + (target - base) - size / 2, a), b - size)
                window = (sp.rnd(start), sp.rnd(start + size))
                if windows and window[0] < windows[-1][1]:
                    window = (windows[-1][1], window[1])  # keep what the previous window left
                if window[1] - window[0] >= min_s:
                    windows.append(window)
                break
            base += b - a
    return windows


def plan_items(
    timeline: Timeline,
    *,
    select: SelectFn = app_select,
    probes: int = PROBES,
    min_speech_s: float = MIN_SPEECH_S,
) -> dict[str, Any]:
    """The ``ot-vendor-items/v1`` plan of one timeline."""
    ids = {p.id: f'p{i:02d}' for i, p in enumerate(timeline.participants)}
    chosen = select([(ids[p.id], a, b) for p in timeline.participants for a, b in p.turns])
    participants: dict[str, Any] = {}
    items: list[dict[str, Any]] = []
    for p in timeline.participants:
        item_id = ids[p.id]
        windows = chosen.get(item_id, [])
        selected = sum(b - a for a, b in windows)
        participants[item_id] = {
            'participant_id': p.id,
            'members': list(p.members),
            'n_members': len(p.members),
            'speech_s': sp.rnd(selected),
            'insufficient_speech': selected < min_speech_s,
        }
        if windows:
            items.append(
                {
                    'item_id': item_id,
                    'kind': 'voiceprint',
                    'participant': item_id,
                    'windows': [[sp.rnd(a), sp.rnd(b)] for a, b in windows],
                }
            )
        others = [s for q in timeline.participants if q.id != p.id for s in q.turns]
        clean = sp.subtract(p.turns, others)
        for j, (a, b) in enumerate(probe_windows(clean, probes)):
            items.append(
                {
                    'item_id': f'{item_id}.q{j:02d}',
                    'kind': 'probe',
                    'participant': item_id,
                    'windows': [[a, b]],
                }
            )
    return {
        'schema': VENDOR_ITEMS_SCHEMA,
        'recording_id': timeline.recording_id,
        'dataset': timeline.dataset,
        'recipe': timeline.recipe,
        'seed': timeline.seed,
        'duration_s': timeline.duration_s,
        'participants': participants,
        'items': items,
    }
