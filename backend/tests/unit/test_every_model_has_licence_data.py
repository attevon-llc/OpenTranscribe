"""Every local ASR model states its licence, and a restricted model is never commercial (D4)."""

from __future__ import annotations

import pytest

from app.core import local_asr_catalog as catalog

IDS = [m.id for m in catalog.LOCAL_ASR_MODELS]


def _model(model_id: str) -> catalog.LocalAsrModel:
    found = catalog.get(model_id)
    assert found is not None
    return found


def test_the_catalog_is_not_empty():
    assert len(IDS) == 15


@pytest.mark.parametrize("model_id", IDS)
def test_every_model_names_its_licence_and_where_to_read_it(model_id):
    m = _model(model_id)
    assert m.licence_id
    assert m.licence_url.startswith("https://")


@pytest.mark.parametrize("model_id", IDS)
def test_restricted_tier_means_not_commercial_and_the_reverse(model_id):
    m = _model(model_id)
    assert (m.tier == "restricted") == (not m.commercial_use)


def test_the_only_non_commercial_model_is_crisperwhisper():
    blocked = {m.id for m in catalog.LOCAL_ASR_MODELS if not m.commercial_use}
    assert blocked == {"nyrahealth/faster_CrisperWhisper"}


def test_provider_catalog_rows_carry_the_licence_facts():
    rows = {r["id"]: r for r in catalog.provider_model_dicts()}
    crisper = rows["nyrahealth/faster_CrisperWhisper"]
    assert crisper["licence_id"] == "CC-BY-NC-4.0"
    assert crisper["commercial_use"] is False
    assert rows["large-v3"]["commercial_use"] is True
