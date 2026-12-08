"""The catalog profile: cloud is always hosted, a community admin may tighten, nothing loosens."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest

from app.core import local_asr_catalog as catalog
from app.core.exceptions import AccessDeniedError
from app.core.exceptions import InvalidInputError
from app.services.local_models import catalog_profile as profile_mod


def _model(model_id: str) -> catalog.LocalAsrModel:
    found = catalog.get(model_id)
    assert found is not None
    return found


UNSERVED_CRISPER = _model("nyrahealth/faster_CrisperWhisper")
# A served model the hosted profile must still hide: CrisperWhisper as if the engine served it.
CRISPER = dataclasses.replace(UNSERVED_CRISPER, engine_served=True)
TURBO = _model("large-v3-turbo")
UNSERVED = [m for m in catalog.LOCAL_ASR_MODELS if not m.engine_served]


@pytest.fixture
def crisper_served(monkeypatch):
    models = tuple(CRISPER if m.id == CRISPER.id else m for m in catalog.LOCAL_ASR_MODELS)
    monkeypatch.setattr(catalog, "LOCAL_ASR_MODELS", models)


def _resolve(monkeypatch, *, edition: str, stored: str | None) -> str:
    monkeypatch.setattr(profile_mod, "edition", lambda: edition)
    monkeypatch.setattr(
        profile_mod.system_settings_service, "get_setting", lambda *_a, **_k: stored
    )
    return profile_mod.catalog_profile(cast(Any, SimpleNamespace()))


def test_a_community_deployment_defaults_to_self_hosted(monkeypatch):
    assert _resolve(monkeypatch, edition="community", stored=None) == "self_hosted"


def test_a_community_admin_can_tighten_to_hosted(monkeypatch):
    assert _resolve(monkeypatch, edition="community", stored="hosted") == "hosted"


def test_the_cloud_edition_is_hosted_whatever_is_stored(monkeypatch):
    assert _resolve(monkeypatch, edition="cloud", stored="self_hosted") == "hosted"
    assert _resolve(monkeypatch, edition="cloud", stored=None) == "hosted"


@pytest.mark.parametrize("stored", ["open", "HOSTED", "true", "{}"])
def test_an_unreadable_stored_value_fails_closed_to_hosted(monkeypatch, stored):
    assert _resolve(monkeypatch, edition="community", stored=stored) == "hosted"


def test_a_blank_stored_value_is_the_default(monkeypatch):
    assert _resolve(monkeypatch, edition="community", stored="  ") == "self_hosted"


@pytest.mark.usefixtures("crisper_served")
def test_require_offered_refuses_crisperwhisper_under_hosted_with_403(monkeypatch):
    monkeypatch.setattr(profile_mod, "catalog_profile", lambda _db=None: "hosted")
    with pytest.raises(AccessDeniedError) as err:
        assert profile_mod.require_offered(CRISPER) is CRISPER
    assert err.value.status_code == 403
    detail = err.value.detail
    assert isinstance(detail, dict)
    assert detail["code"] == "model_not_offered_in_profile"
    assert profile_mod.require_offered(TURBO) is TURBO


@pytest.mark.usefixtures("crisper_served")
def test_require_offered_accepts_crisperwhisper_when_self_hosted(monkeypatch):
    monkeypatch.setattr(profile_mod, "catalog_profile", lambda _db=None: "self_hosted")
    assert profile_mod.require_offered(CRISPER) is CRISPER


def test_the_catalog_still_holds_models_the_engine_does_not_serve():
    assert {"medium", "large-v3", UNSERVED_CRISPER.id} <= {m.id for m in UNSERVED}


@pytest.mark.parametrize("profile", catalog.PROFILES)
@pytest.mark.parametrize("model", UNSERVED, ids=lambda m: m.id)
def test_require_offered_refuses_a_model_the_engine_does_not_serve_with_400(
    monkeypatch, profile, model
):
    """No profile offers it, and the refusal says why, not that the licence profile hides it."""
    monkeypatch.setattr(profile_mod, "catalog_profile", lambda _db=None: profile)
    assert model.id not in {m.id for m in catalog.offered_models(profile)}
    with pytest.raises(InvalidInputError) as err:
        profile_mod.require_offered(model)
    assert err.value.status_code == 400
    assert err.value.detail == {
        "code": "local_model_not_served",
        "message": profile_mod.NOT_SERVED_MESSAGE,
    }
