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
from tests.fixtures.unserved_model import UNSERVED_MODEL


def _model(model_id: str) -> catalog.LocalAsrModel:
    found = catalog.get(model_id)
    assert found is not None
    return found


# A served model the hosted profile must still hide: CrisperWhisper, non-commercial.
CRISPER = _model("nyrahealth/faster_CrisperWhisper")
TURBO = _model("large-v3-turbo")
# A model the engine does not serve: a served row switched off (the `unserved_model` fixture's).
UNSERVED = dataclasses.replace(
    _model(UNSERVED_MODEL), engine_served=False, native_source=None, runtimes=()
)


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


def test_require_offered_refuses_crisperwhisper_under_hosted_with_403(monkeypatch):
    monkeypatch.setattr(profile_mod, "catalog_profile", lambda _db=None: "hosted")
    with pytest.raises(AccessDeniedError) as err:
        assert profile_mod.require_offered(CRISPER) is CRISPER
    assert err.value.status_code == 403
    detail = err.value.detail
    assert isinstance(detail, dict)
    assert detail["code"] == "model_not_offered_in_profile"
    assert profile_mod.require_offered(TURBO) is TURBO


def test_require_offered_accepts_crisperwhisper_when_self_hosted(monkeypatch):
    monkeypatch.setattr(profile_mod, "catalog_profile", lambda _db=None: "self_hosted")
    assert profile_mod.require_offered(CRISPER) is CRISPER


def test_the_catalog_serves_every_row_it_holds():
    assert all(m.engine_served for m in catalog.LOCAL_ASR_MODELS)


@pytest.mark.usefixtures("unserved_model")
@pytest.mark.parametrize("profile", catalog.PROFILES)
def test_require_offered_refuses_a_model_the_engine_does_not_serve_with_400(monkeypatch, profile):
    """No profile offers it, and the refusal says why, not that the licence profile hides it."""
    model = UNSERVED
    monkeypatch.setattr(profile_mod, "catalog_profile", lambda _db=None: profile)
    assert model.id not in {m.id for m in catalog.offered_models(profile)}
    with pytest.raises(InvalidInputError) as err:
        profile_mod.require_offered(model)
    assert err.value.status_code == 400
    assert err.value.detail == {
        "code": "local_model_not_served",
        "message": profile_mod.NOT_SERVED_MESSAGE,
    }
