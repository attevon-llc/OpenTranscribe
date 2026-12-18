"""The vocabulary enums equal the CHECK literals of revision v479, so DB, API and i18n cannot drift.

The CHECK lists are parsed out of the revision SOURCE (not the live database), so the test fails
the moment either side is edited alone. A parser that found nothing would pass every assertion,
so each lookup asserts it found its constraint first.
"""

from __future__ import annotations

import re
from enum import StrEnum

import pytest

from app.services.voiceprint_upgrade import vocab
from tests.unit.support._migration_detection import load_revision_module

_SQL = load_revision_module("v479_add_voiceprint_upgrade").UPGRADE_SQL

_CASES: list[tuple[str, str, type[StrEnum]]] = [
    ("ck_voiceprint_upgrade_run_state", "state", vocab.RunState),
    ("ck_voiceprint_upgrade_run_phase", "phase", vocab.Phase),
    ("ck_voiceprint_upgrade_run_legacy_kind", "legacy_kind", vocab.LegacyKind),
    ("ck_voiceprint_upgrade_item_status", "status", vocab.ItemStatus),
    ("ck_speaker_identity_review_reason", "reason", vocab.ReviewReason),
    ("ck_speaker_identity_review_resolution", "resolution", vocab.ReviewResolution),
    ("ck_speaker_profile_voice_state", "voice_state", vocab.VoiceState),
]


def _literals(constraint: str, column: str) -> list[str]:
    """The ``'a', 'b'`` list of ``CHECK (... column IN (...))`` of the named constraint."""
    start = _SQL.index(f"ADD CONSTRAINT {constraint}")
    body = _SQL[start : _SQL.index(";", start)]
    match = re.search(rf"\b{column} IN \(([^)]*)\)", body)
    assert match, f"{constraint}: no `{column} IN (...)` found"
    return re.findall(r"'([^']+)'", match.group(1))


@pytest.mark.parametrize(("constraint", "column", "enum"), _CASES, ids=[c[0] for c in _CASES])
def test_the_enum_equals_the_check(constraint, column, enum):
    literals = _literals(constraint, column)
    assert len(literals) >= 2, "control: the parser found the list"
    assert literals == [member.value for member in enum]


def test_the_open_states_equal_the_partial_unique_index():
    start = _SQL.index("uq_voiceprint_upgrade_run_open")
    where = _SQL[start : _SQL.index(";", start)]
    literals = re.findall(r"'([^']+)'", where)
    assert literals == [state.value for state in vocab.OPEN_STATES]


def test_the_throttle_bounds_equal_the_check():
    start = _SQL.index("ADD CONSTRAINT ck_voiceprint_upgrade_run_throttle")
    body = _SQL[start : _SQL.index(";", start)]
    assert f"BETWEEN {vocab.THROTTLE_MIN} AND {vocab.THROTTLE_MAX}" in body
    assert vocab.THROTTLE_MIN <= vocab.THROTTLE_DEFAULT <= vocab.THROTTLE_MAX


def test_the_item_phases_equal_the_check():
    start = _SQL.index("ADD CONSTRAINT ck_voiceprint_upgrade_item_phase")
    body = _SQL[start : _SQL.index(";", start)]
    assert f"BETWEEN {min(vocab.PHASE_NUMBERS)} AND {max(vocab.PHASE_NUMBERS)}" in body


@pytest.mark.parametrize("path", sorted(vocab.totals_paths()))
def test_zero_totals_has_every_path_bump_totals_accepts(path):
    node: object = vocab.zero_totals()
    for key in path.split("."):
        assert isinstance(node, dict) and key in node, path
        node = node[key]
    assert node == 0, path


def test_totals_paths_cover_every_counter():
    paths = vocab.totals_paths()
    assert "done" in paths and "by_phase.3.review" in paths and "residuals" in paths
    assert len(paths) == 7 + 3 * 6


def test_the_model_literals_equal_the_vocabulary():
    """``app.models`` cannot import the vocabulary (layering), so its literals are pinned here."""
    from app.models import voiceprint_upgrade as model

    assert tuple(m.value for m in vocab.RunState) == model.RUN_STATES
    assert tuple(m.value for m in vocab.OPEN_STATES) == model.OPEN_STATES
    assert tuple(m.value for m in vocab.Phase) == model.PHASES
    assert tuple(m.value for m in vocab.LegacyKind) == model.LEGACY_KINDS
    assert tuple(m.value for m in vocab.ItemStatus) == model.ITEM_STATUSES
    assert tuple(m.value for m in vocab.ReviewReason) == model.REVIEW_REASONS
    assert tuple(m.value for m in vocab.ReviewResolution) == model.REVIEW_RESOLUTIONS
    assert (model.THROTTLE_MIN, model.THROTTLE_MAX, model.THROTTLE_DEFAULT) == (
        vocab.THROTTLE_MIN,
        vocab.THROTTLE_MAX,
        vocab.THROTTLE_DEFAULT,
    )
