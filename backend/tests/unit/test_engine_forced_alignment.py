"""Word re-timing by forced alignment (lane RF-AL): the admin setting to the engine request.

``engine.forced_alignment_languages`` is a DB-backed list of ISO 639-1 codes (empty = off). It
travels in the frozen config snapshot to ``AsrOptions.align_languages``, which the request
carries only when the engine advertises ``jobs.align``: an engine without an alignment model
keeps Whisper's word times instead of failing the job.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.api.endpoints import engine_settings as es
from app.core.constants import FORCED_ALIGNMENT_LANGUAGES_KEY
from app.engine_client import contract
from app.engine_client import request_builder as rb
from app.transcription.engine.config import EngineConfig
from app.transcription.engine.config import parse_alignment_languages

pytestmark = pytest.mark.unit

FEATURES = frozenset({"jobs.asr", "jobs.assembly", "jobs.diarize", "jobs.align"})


def _inputs(snapshot: dict[str, Any]) -> rb.EngineJobInputs:
    return rb.EngineJobInputs(
        job_id="3f2b8a14-6c1e-4d7a-9b0e-1a2b3c4d5e6f",
        file_ref="c9b1d3e2-1111-2222-3333-444455556666",
        owner_uuid="0f8fad5b-d9cb-469f-a165-70867728950e",
        bucket="media",
        key="k",
        snapshot={"source_language": "en", "enable_diarization": True, **snapshot},
        family="whisper",
    )


def test_stored_languages_are_parsed_sorted_lower_case_and_unique():
    assert parse_alignment_languages(" EN, de,,en ") == ("de", "en")
    assert parse_alignment_languages("") == ()
    assert parse_alignment_languages(None) == ()


def test_the_update_accepts_only_languages_with_a_pinned_model():
    assert es._normalise_alignment_languages(["EN"]) == "en"
    assert es._normalise_alignment_languages("en, en") == "en"
    assert es._normalise_alignment_languages([]) == ""
    with pytest.raises(HTTPException) as err:
        es._normalise_alignment_languages(["en", "xx"])
    assert err.value.status_code == 422 and "xx" in str(err.value.detail)


def test_the_setting_reads_back_as_a_list_and_defaults_to_off():
    assert es._coerce("forced_alignment_languages", "en") == ["en"]
    assert es._coerce("forced_alignment_languages", "") == []
    assert es._KEYS["forced_alignment_languages"] == FORCED_ALIGNMENT_LANGUAGES_KEY
    assert es._ENV_DEFAULTS["forced_alignment_languages"] == (None, "")


def test_the_db_value_reaches_the_snapshot_and_survives_the_round_trip(monkeypatch):
    def fake_map(_db, keys):
        assert FORCED_ALIGNMENT_LANGUAGES_KEY in keys
        return {FORCED_ALIGNMENT_LANGUAGES_KEY: "en"}

    monkeypatch.setattr("app.services.system_settings_service.get_settings_map", fake_map)
    config = EngineConfig.from_db_with_env_fallback(MagicMock(spec=Session))
    assert config.forced_alignment_languages == ("en",)
    snapshot = config.to_snapshot()
    assert snapshot["forced_alignment_languages"] == ["en"]
    assert EngineConfig.from_snapshot(snapshot).forced_alignment_languages == ("en",)
    assert EngineConfig().forced_alignment_languages == ()


def test_listed_languages_reach_the_request_with_their_feature():
    req = rb.build_job_request(
        _inputs({"forced_alignment_languages": ["en"]}), secret="s", engine_features=FEATURES
    )
    assert list(req.asr.align_languages) == ["en"]
    assert "jobs.align" in req.required_features
    assert list(req.required_features) == contract.required_features(req)


def test_no_languages_ask_for_nothing():
    req = rb.build_job_request(_inputs({}), secret="s", engine_features=FEATURES)
    assert list(req.asr.align_languages) == []
    assert "jobs.align" not in req.required_features


def test_an_engine_without_an_aligner_keeps_whisper_times_instead_of_failing():
    req = rb.build_job_request(
        _inputs({"forced_alignment_languages": ["en"]}),
        secret="s",
        engine_features=FEATURES - {"jobs.align"},
    )
    assert list(req.asr.align_languages) == []
    assert "jobs.align" not in req.required_features
