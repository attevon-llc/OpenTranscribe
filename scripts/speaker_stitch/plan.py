"""Plan one conversation end to end (layout, cut points, gains, bed) into a manifest dict."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .bed import build_bed
from .clips import Catalogue
from .compose import ComposeParams, ConversationModel, compose
from .finalize import finalize_placements
from .loudness import LoudnessFn
from .render import build_manifest


@dataclass(frozen=True)
class BuildRules:
    """Audio-side settings shared by every conversation of a build."""

    root: Path
    sources: tuple[str, ...]
    guard_s: float = 0.5
    min_clip_s: float = 0.4
    max_clip_s: float = 30.0
    min_roll_s: float = 0.1
    max_roll_s: float = 0.3
    target_lufs: float = -23.0


def plan_manifest(
    name: str,
    params: ComposeParams,
    cat: Catalogue,
    model: ConversationModel,
    loudness: LoudnessFn,
    rules: BuildRules,
) -> dict[str, Any]:
    """Compose, snap cut points, match loudness and add the room-tone bed.

    The result lacks only the output hashes that :func:`speaker_stitch.render.render` adds.
    """
    keys, placements, stats = compose(cat.clips, params, model)
    finalize_placements(
        placements, rules.root, loudness, rules.target_lufs, rules.min_roll_s, rules.max_roll_s
    )
    used = {(p.clip.dataset, p.clip.meeting) for p in placements}
    quiet = [q for k, q in sorted(cat.quiet.items()) if k in used] or list(cat.quiet.values())
    bed = build_bed(
        quiet,
        stats['total_samples'],
        params.seed,
        rules.root,
        loudness,
        rules.target_lufs - model.snr_db,
    )
    return build_manifest(
        name,
        keys,
        placements,
        bed,
        stats,
        list(rules.sources),
        {'guard_s': rules.guard_s, 'min_clip_s': rules.min_clip_s, 'max_clip_s': rules.max_clip_s},
        {
            'target_lufs': rules.target_lufs,
            'bed_snr_db': model.snr_db,
            'min_roll_s': rules.min_roll_s,
            'max_roll_s': rules.max_roll_s,
        },
    )
