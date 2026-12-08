"""Parakeet TDT-CTC 110M is built but not offered until the light-model measurement decides.

The row exists and is held to the engine's manifest and descriptor schema, so turning it on is a
flag and a regeneration, not new code; with the flag off it is in no list the application or
the engine reads.
"""

from __future__ import annotations

import importlib.util
import json
import tomllib
from pathlib import Path

import pytest

from app.core import local_asr_catalog as catalog

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "generate-engine-model-catalog.py"


@pytest.fixture(scope="module")
def gen():
    spec = importlib.util.spec_from_file_location("generate_engine_model_catalog", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _manifest() -> dict:
    return tomllib.loads((REPO / "engine" / "models" / "manifest.toml").read_text("utf-8"))


def test_the_model_is_not_offered_until_the_measurement_turns_it_on():
    assert catalog.PARAKEET_110M_OFFERED is False
    entry = catalog.PARAKEET_110M
    assert catalog.get(entry.id) is None
    assert entry not in catalog.LOCAL_ASR_MODELS
    assert entry.id not in catalog.LOCAL_ASR_MODEL_IDS
    for profile in catalog.PROFILES:
        assert entry not in catalog.offered_models(profile)
    assert entry.id not in {m["id"] for m in catalog.provider_model_dicts()}


def test_the_row_agrees_with_the_manifest_set_the_engine_pulls(gen):
    entry = catalog.PARAKEET_110M
    assert gen.manifest_problems((entry,), _manifest()) == []
    model_set = _manifest()["sets"][entry.engine_id]
    pinned = {f["name"] for f in model_set["files"]}
    assert set(entry.files) <= pinned
    assert entry.acceptance_required and model_set["acceptance"]["file"] in pinned


def test_the_row_is_a_light_english_commercial_model_the_hosted_profile_would_offer():
    entry = catalog.PARAKEET_110M
    assert (entry.tier, entry.family, entry.runtimes) == ("light", "parakeet", ("scriptrs",))
    assert entry.english_only and entry.languages == ("en",)
    assert entry.licence_id == "CC-BY-4.0" and entry.commercial_use
    assert entry.timestamp_grid_ms > 0
    assert not entry.recommended_for, "a recommendation is the measurement's to give"


def test_turning_it_on_yields_a_descriptor_the_engine_reads(gen):
    with_it = (*catalog.LOCAL_ASR_MODELS, catalog.PARAKEET_110M)
    doc = json.loads(gen.render(with_it))
    row = next(m for m in doc["models"] if m["engine_id"] == "parakeet-tdt-ctc-110m")
    assert row["tier"] == "light" and row["languages"] == ["en"]
    assert row["licence"]["acceptance_required"] is True
    assert row["runtimes"] == ["scriptrs"]


def test_the_row_carries_the_measured_word_time_offset():
    # Measured 2026-12-08 (AMI dev, 18 meetings): words start +0.106 s late at offset 0, so the
    # row is ready to offer with the correction, not the uncalibrated 0.
    assert catalog.PARAKEET_110M.timing_offset_ms == -100
