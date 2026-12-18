"""ONE builder for the transcript plane's semantic leg (#1232, plan 2.3).

There were five copy-pasted ``{"neural": {"embedding": ...}}`` dicts. With an app-side
embedding provider each would have needed its own ``knn`` arm, and a copy that kept building
``neural`` would query a model that is no longer deployed and silently return nothing. The
sweep is over the source, so a NEW inline clause fails, not just the known sites.

The speaker / voiceprint plane also names its vector field ``embedding`` and builds its own
``knn`` with app-side voiceprints over the speaker indices; those modules are listed in
:data:`_SPEAKER_PLANE` with the reason, and an entry that no longer matches fails, so the list
can only shrink.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

APP = Path(__file__).resolve().parents[2] / "app"
BUILDER = APP / "services" / "search" / "semantic_clause.py"

_VOICEPRINTS = "speaker-plane kNN over voiceprints in the speaker indices, not the chunk index"

#: Module (relative to ``app/``) -> why its ``knn`` is not a transcript semantic leg.
_SPEAKER_PLANE: dict[str, str] = {
    "services/opensearch_service/knn_health.py": _VOICEPRINTS,
    "services/opensearch_service/clusters.py": _VOICEPRINTS,
    "services/opensearch_service/matching.py": _VOICEPRINTS,
    "services/opensearch_service/profiles.py": _VOICEPRINTS,
    "services/speakers/profile_embedding_service.py": _VOICEPRINTS,
    "services/speakers/similarity_service.py": _VOICEPRINTS,
    "services/speaker_matching/match_storage.py": _VOICEPRINTS,
}


def _is_str(node: ast.AST | None, value: str) -> bool:
    return isinstance(node, ast.Constant) and node.value == value


def _inline_semantic_clauses(tree: ast.AST) -> list[int]:
    """Line numbers of ``{"neural": {"embedding": ...}}`` / ``{"knn": {"embedding": ...}}``."""
    found: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values, strict=True):
            if not (_is_str(key, "neural") or _is_str(key, "knn")):
                continue
            if isinstance(value, ast.Dict) and any(_is_str(k, "embedding") for k in value.keys):
                found.append(node.lineno)
    return found


@functools.cache
def _offenders() -> dict[str, list[int]]:
    offenders: dict[str, list[int]] = {}
    for path in sorted(APP.rglob("*.py")):
        if path == BUILDER:
            continue
        lines = _inline_semantic_clauses(ast.parse(path.read_text(), filename=str(path)))
        if lines:
            offenders[str(path.relative_to(APP))] = lines
    return offenders


def test_no_inline_semantic_clause_outside_the_builder() -> None:
    unexpected = {m: lines for m, lines in _offenders().items() if m not in _SPEAKER_PLANE}
    assert unexpected == {}, (
        "Build the semantic leg with services/search/semantic_clause.semantic_clause(); "
        "an inline neural/knn dict ignores SEARCH_EMBEDDING_PROVIDER."
    )


def test_every_speaker_plane_exemption_still_matches() -> None:
    stale = sorted(set(_SPEAKER_PLANE) - set(_offenders()))
    assert stale == [], f"remove stale exemptions: {stale}"


def test_the_builder_itself_is_seen_by_the_detector() -> None:
    """Control: the detector matches both shapes, so an empty sweep is not a blind one."""
    lines = _inline_semantic_clauses(ast.parse(BUILDER.read_text()))

    assert len(lines) == 2
