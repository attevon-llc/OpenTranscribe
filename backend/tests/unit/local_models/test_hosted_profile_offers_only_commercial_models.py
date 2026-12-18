"""The hosted profile offers only commercially usable models with word times (D4).

CrisperWhisper (CC-BY-NC-4.0) is the served model the hosted profile must hide; self-hosted
deployments list it as restricted.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from typing import cast
from unittest.mock import MagicMock

import pytest

from app.api.endpoints.asr import asr_provider_catalog
from app.api.endpoints.local_models import local_models
from app.core import local_asr_catalog as catalog
from app.core.exceptions import AccessDeniedError
from app.services.asr import asr_provider_policy
from app.services.local_models import catalog_profile
from app.services.local_models import engine_install
from app.services.local_models import licence_acceptance
from app.services.local_models import model_choice

CRISPER = "nyrahealth/faster_CrisperWhisper"
# The endpoint bodies read neither: the profile, acceptance and engine lookups are patched.
NO_DB = cast(Any, None)
NO_USER = cast(Any, None)


def _served_ids() -> set[str]:
    return {m.id for m in catalog.LOCAL_ASR_MODELS if m.engine_served}


def test_self_hosted_offers_every_served_model():
    assert {m.id for m in catalog.offered_models("self_hosted")} == _served_ids()


def test_self_hosted_offers_a_served_restricted_model():
    assert CRISPER in {m.id for m in catalog.offered_models("self_hosted")}


def test_hosted_does_not_offer_crisperwhisper():
    offered = {m.id for m in catalog.offered_models("hosted")}
    assert CRISPER not in offered
    assert offered == _served_ids() - {CRISPER}


def test_hosted_offers_only_models_with_word_times():
    assert all(m.timestamp_grid_ms > 0 for m in catalog.offered_models("hosted"))


def test_an_unknown_profile_is_refused_rather_than_read_as_open():
    with pytest.raises(ValueError, match="profile"):
        catalog.offered_models("anything-else")


@pytest.fixture
def hosted(monkeypatch):
    monkeypatch.setattr(catalog_profile, "catalog_profile", lambda _db=None: "hosted")


@pytest.fixture
def self_hosted(monkeypatch):
    monkeypatch.setattr(catalog_profile, "catalog_profile", lambda _db=None: "self_hosted")


@pytest.fixture
def library_env(monkeypatch):
    monkeypatch.setattr(licence_acceptance, "accepted_map", lambda _db, _entries: {})
    monkeypatch.setattr(local_models, "_active_model", lambda: "large-v3-turbo")
    monkeypatch.setattr(engine_install, "read_sets", dict)
    monkeypatch.setattr(local_models.streaming_models, "entries", lambda *_a: [])
    monkeypatch.setattr(local_models, "refuse_on_lite", lambda _code: None)


@pytest.mark.usefixtures("library_env", "hosted")
def test_the_model_library_does_not_list_crisperwhisper_when_hosted():
    response = local_models.list_local_models(db=NO_DB, current_user=NO_USER)
    assert response.profile == "hosted"
    assert CRISPER not in {m.id for m in response.models}
    assert "large-v3-turbo" in {m.id for m in response.models}


@pytest.mark.usefixtures("library_env", "self_hosted")
def test_the_model_library_lists_crisperwhisper_as_restricted_when_self_hosted():
    response = local_models.list_local_models(db=NO_DB, current_user=NO_USER)
    crisper = next(m for m in response.models if m.id == CRISPER)
    assert response.profile == "self_hosted"
    assert crisper.restricted is True
    assert crisper.commercial_use is False
    assert crisper.recommended_for == []


def test_the_provider_catalog_hides_crisperwhisper_when_hosted(monkeypatch, hosted):
    monkeypatch.setattr(
        asr_provider_policy,
        "load_policy",
        lambda _db: asr_provider_policy.ProviderPolicy(None, True),
    )
    monkeypatch.setattr(engine_install, "served_engine_ids", lambda: frozenset())
    user = SimpleNamespace(role="super_admin")
    body = asr_provider_catalog.get_providers(current_user=cast(Any, user), db=NO_DB)
    local = next(p for p in body["providers"] if p["id"] == "local")
    ids = {m["id"] for m in local["models"]}
    assert CRISPER not in ids
    assert "large-v3-turbo" in ids


def test_a_hosted_per_file_choice_of_crisperwhisper_is_a_403(monkeypatch, hosted):
    monkeypatch.setattr("app.utils.lite_mode.refuse_on_lite", lambda _code: None)
    with pytest.raises(AccessDeniedError) as err:
        model_choice.require_servable_whisper_model(CRISPER, MagicMock())
    assert err.value.status_code == 403
    detail = err.value.detail
    assert isinstance(detail, dict)
    assert detail["code"] == "model_not_offered_in_profile"


def test_the_alias_of_crisperwhisper_is_refused_too(monkeypatch, hosted):
    monkeypatch.setattr("app.utils.lite_mode.refuse_on_lite", lambda _code: None)
    with pytest.raises(AccessDeniedError):
        model_choice.require_servable_whisper_model("crisperwhisper", MagicMock())
