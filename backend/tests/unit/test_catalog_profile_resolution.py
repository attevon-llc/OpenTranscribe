"""The catalog profile: cloud is always hosted, a community admin may tighten, nothing loosens."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest

from app.core import local_asr_catalog as catalog
from app.core.exceptions import AccessDeniedError
from app.services.local_models import catalog_profile as profile_mod


def _model(model_id: str) -> catalog.LocalAsrModel:
    found = catalog.get(model_id)
    assert found is not None
    return found


CRISPER = _model("nyrahealth/faster_CrisperWhisper")
LARGE = _model("large-v3")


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
    assert profile_mod.require_offered(LARGE) is LARGE


def test_require_offered_accepts_crisperwhisper_when_self_hosted(monkeypatch):
    monkeypatch.setattr(profile_mod, "catalog_profile", lambda _db=None: "self_hosted")
    assert profile_mod.require_offered(CRISPER) is CRISPER
