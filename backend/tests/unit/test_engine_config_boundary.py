"""Guard the boundary-acoustic settings on EngineConfig (issue #193).

The acoustic re-check is DB-controlled: the flags
ride on ``EngineConfig`` so the engine job stays DB-free. These tests pin that wiring —
defaults, env resolution, and (critically) snapshot round-trip — so an engine refactor
that drops the fields fails loudly instead of silently disabling the feature.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.transcription.engine.config import EngineConfig


@pytest.fixture(autouse=True)
def _no_stored_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """No admin override is stored, so the environment is what resolves."""
    monkeypatch.setattr(
        "app.services.system_settings_service.get_settings_map", lambda _db, _keys: {}
    )


def _from_environment() -> EngineConfig:
    return EngineConfig.from_db_with_env_fallback(MagicMock(spec=Session))


def test_acoustic_defaults_off() -> None:
    cfg = _from_environment()
    assert cfg.boundary_acoustic_recheck_enabled is False
    assert cfg.boundary_acoustic_cosine_margin == pytest.approx(0.05)
    assert cfg.boundary_acoustic_max_word_dur == pytest.approx(1.0)


def test_acoustic_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENGINE_BOUNDARY_ACOUSTIC_RECHECK_ENABLED", "true")
    monkeypatch.setenv("ENGINE_BOUNDARY_ACOUSTIC_COSINE_MARGIN", "0.11")
    monkeypatch.setenv("ENGINE_BOUNDARY_ACOUSTIC_MAX_WORD_DUR", "0.7")
    cfg = _from_environment()
    assert cfg.boundary_acoustic_recheck_enabled is True
    assert cfg.boundary_acoustic_cosine_margin == pytest.approx(0.11)
    assert cfg.boundary_acoustic_max_word_dur == pytest.approx(0.7)


def test_acoustic_survives_snapshot_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine job serializes its config via to_snapshot/from_snapshot."""
    monkeypatch.setenv("ENGINE_BOUNDARY_ACOUSTIC_RECHECK_ENABLED", "true")
    monkeypatch.setenv("ENGINE_BOUNDARY_ACOUSTIC_COSINE_MARGIN", "0.09")
    monkeypatch.setenv("ENGINE_BOUNDARY_ACOUSTIC_MAX_WORD_DUR", "0.8")
    cfg = _from_environment()

    snap = cfg.to_snapshot()
    assert snap["boundary_acoustic_recheck_enabled"] is True
    assert snap["boundary_acoustic_cosine_margin"] == pytest.approx(0.09)

    restored = EngineConfig.from_snapshot(snap)
    assert restored.boundary_acoustic_recheck_enabled is True
    assert restored.boundary_acoustic_cosine_margin == pytest.approx(0.09)
    assert restored.boundary_acoustic_max_word_dur == pytest.approx(0.8)


def test_junk_acoustic_env_falls_back_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENGINE_BOUNDARY_ACOUSTIC_COSINE_MARGIN", "not-a-number")
    cfg = _from_environment()
    assert cfg.boundary_acoustic_cosine_margin == pytest.approx(0.05)


def test_snapshot_round_trip_carries_no_speaker_count_key() -> None:
    """Diarization detects any number of speakers; no stage hands a count or range along."""
    snap = _from_environment().to_snapshot()
    assert not {"min_speakers", "max_speakers", "num_speakers"} & set(snap)

    restored = EngineConfig.from_snapshot(snap)
    assert not {"min_speakers", "max_speakers", "num_speakers"} & set(restored.to_snapshot())
