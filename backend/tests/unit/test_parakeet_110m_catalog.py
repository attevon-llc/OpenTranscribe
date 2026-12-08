"""Parakeet TDT-CTC 110M is offered: measured (encoder parity with NeMo, AMI dev WER, word-time
offset), listed in every profile, served by the engine's default configuration and held to the
engine's manifest and descriptor files. Its licence must be accepted before it is downloaded.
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


def test_the_model_is_offered_in_every_profile():
    assert catalog.PARAKEET_110M_OFFERED is True
    entry = catalog.PARAKEET_110M
    assert catalog.get(entry.id) is entry
    assert entry.id in catalog.LOCAL_ASR_MODEL_IDS
    for profile in catalog.PROFILES:
        assert entry in catalog.offered_models(profile), profile
    assert entry.id in {m["id"] for m in catalog.provider_model_dicts()}
    assert catalog.served_model_id(entry.id) == entry.id


def test_offering_it_leaves_the_default_batch_model_unchanged():
    assert catalog.DEFAULT_MODEL_ID == "large-v3-turbo"
    assert not catalog.PARAKEET_110M.is_default


def test_the_engine_descriptors_and_default_config_serve_it():
    descriptors = json.loads((REPO / "engine" / "config" / "models.gen.json").read_text("utf-8"))
    assert "parakeet-tdt-ctc-110m" in {m["engine_id"] for m in descriptors["models"]}
    defaults = tomllib.loads((REPO / "engine" / "config" / "defaults.toml").read_text("utf-8"))
    table = defaults["models"]["parakeet-tdt-ctc-110m"]
    model_set = _manifest()["sets"]["parakeet-tdt-ctc-110m"]
    assert table["scriptrs"]["dir"] == (
        f"/models/engine/{model_set['dir']}/{model_set['revision']}"
    )
    assert table["backend"] == "scriptrs"
    assert table["residency"] == "lazy"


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
