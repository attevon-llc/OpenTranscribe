"""Every surface that lists local ASR models reads the one catalog (#366 P1).

Three lists once disagreed (the provider catalog, the per-file validator and the discovery
table). These tests pin that each remaining surface serves exactly the catalog's id set, so a
model added to ``core/local_asr_catalog`` reaches all of them or the build fails.
"""

from __future__ import annotations

from typing import Any
from typing import cast

import pytest

from app.api.endpoints.local_models import local_models
from app.core import local_asr_catalog as catalog
from app.schemas.processing_request import VALID_LOCAL_ASR_MODELS
from app.services.asr.catalog import ASR_PROVIDER_CATALOG


@pytest.fixture(autouse=True)
def _self_hosted_profile(monkeypatch):
    """The profile is read from the database; these tests are about the model rules."""
    from app.services.local_models import catalog_profile

    monkeypatch.setattr(catalog_profile, "catalog_profile", lambda _db=None: "self_hosted")


def test_the_catalog_lists_both_families():
    assert {m.family for m in catalog.LOCAL_ASR_MODELS} == {"whisper", "parakeet"}


def test_provider_catalog_local_models_are_the_catalog_ids():
    served = {m["id"] for m in ASR_PROVIDER_CATALOG["local"]["models"]}
    assert served == set(catalog.LOCAL_ASR_MODEL_IDS)


def test_provider_catalog_carries_family_languages_and_grid():
    by_id = {m["id"]: m for m in ASR_PROVIDER_CATALOG["local"]["models"]}
    parakeet = by_id["parakeet-tdt-0.6b-v3"]
    assert (parakeet["family"], parakeet["language_count"], parakeet["timestamp_grid_ms"]) == (
        "parakeet",
        25,
        80,
    )
    assert by_id["large-v3"]["language_count"] == 99


def test_per_file_validator_set_is_the_catalog_ids():
    assert set(VALID_LOCAL_ASR_MODELS) == set(catalog.LOCAL_ASR_MODEL_IDS)


def test_the_model_library_lists_the_catalog_ids_the_engine_serves(monkeypatch):
    monkeypatch.setattr(local_models, "_active_model", lambda: "large-v3-turbo")
    monkeypatch.setattr(local_models.engine_install, "read_sets", lambda: None)
    # No database here: no licence is accepted (the 110M row needs one).
    monkeypatch.setattr(
        local_models.licence_acceptance,
        "accepted_map",
        lambda _db, entries: {e.id: False for e in entries if e.acceptance_required},
    )
    monkeypatch.setattr(local_models.streaming_models, "entries", lambda _accepted, _sets: [])
    response = local_models.list_local_models(current_user=cast(Any, None))
    served = [m.id for m in catalog.LOCAL_ASR_MODELS if m.engine_served]
    light = next(m for m in response.models if m.id == "parakeet-tdt-ctc-110m")
    assert light.licence_acceptance_required and not light.licence_accepted
    assert [m.id for m in response.models] == served
    assert {"medium", "nyrahealth/faster_CrisperWhisper"} <= set(served)
    parakeet = next(m for m in response.models if m.id == "parakeet-tdt-0.6b-v2")
    assert (parakeet.family, parakeet.language_count, parakeet.timestamp_grid_ms) == (
        "parakeet",
        1,
        80,
    )


def test_a_parakeet_model_cannot_be_the_pinned_python_worker_model():
    from fastapi import HTTPException

    from app.api.endpoints.local_models import asr_local_model

    body = asr_local_model._SetLocalModelRequest(model_name="parakeet-tdt-0.6b-v3")
    with pytest.raises(HTTPException) as caught:
        asr_local_model.set_active_local_model.__wrapped__(
            request=None, body=body, response=None, db=None, current_user=None
        )
    assert caught.value.status_code == 400
    detail = caught.value.detail
    assert isinstance(detail, dict)
    assert detail["code"] == "local_model_not_pinnable"
