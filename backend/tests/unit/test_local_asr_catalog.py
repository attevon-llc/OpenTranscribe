"""The local ASR catalog is the single source for every surface that lists models (#1246).

The settings list, the provider catalog, the per-file validator, the ``/local-model/set``
allow-list and ``scripts/download-models.py`` all read ``core/local_asr_catalog``. These tests
pin that they agree with it and that the catalog agrees with faster-whisper 1.2.1's model table
(recorded below: the backend does not install faster-whisper).
"""

from __future__ import annotations

import re

import pytest

from app.core import local_asr_catalog as catalog
from app.schemas.processing_request import VALID_LOCAL_ASR_MODELS
from app.services.asr.catalog import ASR_PROVIDER_CATALOG

EXPECTED_IDS = {
    "tiny",
    "tiny.en",
    "base",
    "base.en",
    "small",
    "small.en",
    "medium",
    "medium.en",
    "large-v1",
    "large-v2",
    "large-v3",
    "large-v3-turbo",
    "distil-large-v3.5",
    "distil-large-v3",
    "distil-large-v2",
    "distil-medium.en",
    "distil-small.en",
    "nyrahealth/faster_CrisperWhisper",
    "parakeet-tdt-0.6b-v3",
    "parakeet-tdt-0.6b-v2",
    "parakeet-tdt-ctc-110m",
}


def test_catalog_holds_the_eighteen_whisper_models_and_three_parakeet():
    assert {m.id for m in catalog.LOCAL_ASR_MODELS} == EXPECTED_IDS
    assert len(catalog.LOCAL_ASR_MODELS) == 21


def test_per_file_validator_set_is_the_catalog():
    assert VALID_LOCAL_ASR_MODELS == catalog.LOCAL_ASR_MODEL_IDS


def test_every_entry_is_complete():
    assert catalog.LOCAL_ASR_MODELS
    for m in catalog.LOCAL_ASR_MODELS:
        assert "/" in m.repo_id, m.id
        assert m.approx_bytes > 0, m.id
        assert m.vram_hint_gb > 0, m.id
        assert m.display_name, m.id
        assert m.language_support in {"multilingual", "english_only", "english_optimized"}


def test_ids_and_engine_ids_are_unique():
    ids = [m.id for m in catalog.LOCAL_ASR_MODELS]
    engine_ids = [m.engine_id for m in catalog.LOCAL_ASR_MODELS]
    assert len(set(ids)) == len(ids)
    assert len(set(engine_ids)) == len(engine_ids)


def test_every_entry_states_what_the_engine_needs():
    assert catalog.LOCAL_ASR_MODELS
    for m in catalog.LOCAL_ASR_MODELS:
        assert m.family in {"whisper", "parakeet"}, m.id
        assert m.licence_id and m.licence_url.startswith("https://"), m.id
        assert m.timestamp_grid_ms > 0, m.id
        assert m.languages, m.id
        assert m.tasks and m.files, m.id
        assert bool(m.runtimes) is m.engine_served, m.id
        assert re.fullmatch(r"[0-9a-f]{40}", m.revision), m.id
        assert set(m.required_files) <= set(m.files) or m.family == "whisper", m.id


def test_parakeet_v3_serves_exactly_the_25_languages_of_its_model_card():
    v3 = catalog.get("parakeet-tdt-0.6b-v3")
    assert v3 is not None
    assert len(v3.languages) == 25
    assert set(v3.languages) == set(catalog.PARAKEET_V3_LANGUAGES)
    assert (v3.family, v3.timestamp_grid_ms, v3.licence_id) == ("parakeet", 80, "CC-BY-4.0")
    assert v3.runtimes == ("scriptrs",)


def test_parakeet_v2_is_english_only():
    v2 = catalog.get("parakeet-tdt-0.6b-v2")
    assert v2 is not None
    assert v2.languages == ("en",)
    assert v2.english_only


def test_a_parakeet_snapshot_needs_its_weights_and_vocabulary():
    for model_id, vocab in (
        ("parakeet-tdt-0.6b-v3", "parakeet_vocab.json"),
        ("parakeet-tdt-0.6b-v2", "vocab.txt"),
    ):
        entry = catalog.get(model_id)
        assert entry is not None
        assert set(entry.required_files) == {"model.safetensors", vocab}


def test_translation_flag_and_task_list_agree():
    assert catalog.LOCAL_ASR_MODELS
    for m in catalog.LOCAL_ASR_MODELS:
        assert ("translate" in m.tasks) is m.supports_translation, m.id


def test_only_crisperwhisper_is_non_commercial_and_restricted():
    restricted = [m.id for m in catalog.LOCAL_ASR_MODELS if m.tier == "restricted"]
    non_commercial = [m.id for m in catalog.LOCAL_ASR_MODELS if not m.commercial_use]
    assert restricted == non_commercial == ["nyrahealth/faster_CrisperWhisper"]


def test_exactly_one_default_and_it_is_turbo():
    defaults = [m.id for m in catalog.LOCAL_ASR_MODELS if m.is_default]
    assert defaults == ["large-v3-turbo"]


#: ``_MODELS`` of faster-whisper 1.2.1 (``faster_whisper/utils.py``), the short ids the catalog
#: lists, recorded from the pinned release.
FASTER_WHISPER_1_2_1_REPOS = {
    "tiny.en": "Systran/faster-whisper-tiny.en",
    "tiny": "Systran/faster-whisper-tiny",
    "base.en": "Systran/faster-whisper-base.en",
    "base": "Systran/faster-whisper-base",
    "small.en": "Systran/faster-whisper-small.en",
    "small": "Systran/faster-whisper-small",
    "medium.en": "Systran/faster-whisper-medium.en",
    "medium": "Systran/faster-whisper-medium",
    "large-v1": "Systran/faster-whisper-large-v1",
    "large-v2": "Systran/faster-whisper-large-v2",
    "large-v3": "Systran/faster-whisper-large-v3",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}


def test_short_ids_map_to_the_repo_faster_whisper_uses():
    short_ids = {
        m.id: m.repo_id
        for m in catalog.LOCAL_ASR_MODELS
        if "/" not in m.id and m.family == "whisper"
    }
    assert short_ids == {
        **FASTER_WHISPER_1_2_1_REPOS,
        "distil-large-v3": "Systran/faster-distil-whisper-large-v3",
        "distil-large-v3.5": "distil-whisper/distil-large-v3.5-ct2",
        "distil-large-v2": "Systran/faster-distil-whisper-large-v2",
        "distil-medium.en": "Systran/faster-distil-whisper-medium.en",
        "distil-small.en": "Systran/faster-distil-whisper-small.en",
    }


def test_provider_catalog_local_models_are_the_catalog_in_order():
    local = ASR_PROVIDER_CATALOG["local"]
    assert [m["id"] for m in local["models"]] == [m.id for m in catalog.LOCAL_ASR_MODELS]
    for served, entry in zip(local["models"], catalog.LOCAL_ASR_MODELS, strict=True):
        assert served["display_name"] == entry.display_name
        assert served["supports_translation"] is entry.supports_translation
        assert served["language_support"] == entry.language_support
        assert served["approx_bytes"] == entry.approx_bytes
        assert served["vram_hint_gb"] == entry.vram_hint_gb
        assert bool(served.get("is_default")) is entry.is_default
        assert served["supports_diarization"] is True
        assert served["price_per_min_batch"] == 0


def test_capabilities_unchanged_for_the_models_the_old_catalog_listed():
    """language_support/translation for the eight pre-existing ids must not drift."""
    expected = {
        "large-v3-turbo": ("english_optimized", False),
        "large-v3": ("multilingual", True),
        "large-v2": ("multilingual", True),
        "medium": ("multilingual", True),
        "small": ("multilingual", True),
        "base": ("multilingual", True),
        "tiny": ("multilingual", True),
        "nyrahealth/faster_CrisperWhisper": ("multilingual", False),
    }
    for model_id, (lang, translate) in expected.items():
        entry = catalog.get(model_id)
        assert entry is not None
        assert (entry.language_support, entry.supports_translation) == (lang, translate)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("large-v3", "large-v3"),
        ("tiny.en", "tiny.en"),
        ("crisperwhisper", "nyrahealth/faster_CrisperWhisper"),
        ("faster_crisperwhisper", "nyrahealth/faster_CrisperWhisper"),
        ("nyrahealth/CrisperWhisper", "nyrahealth/faster_CrisperWhisper"),
        ("nyrahealth/faster_CrisperWhisper", "nyrahealth/faster_CrisperWhisper"),
        ("distil-large-v3", "distil-large-v3"),
        ("turbo", "large-v3-turbo"),
        ("large", "large-v3"),
        ("someone/else-ct2", None),
        ("Systran/faster-whisper-tiny", None),
        ("", None),
        ("../etc/passwd", None),
    ],
)
def test_canonical_id(name, expected):
    assert catalog.canonical_id(name) == expected


def test_get_returns_none_for_an_alias_and_an_unknown_id():
    assert catalog.get("crisperwhisper") is None
    assert catalog.get("nope") is None
    assert catalog.get("tiny") is not None
