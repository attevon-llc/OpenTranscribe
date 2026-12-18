"""Models the engine does not serve: never offered, and a stored one reads as the default.

The engine serves every catalog row (the Whisper family faster-whisper names, CrisperWhisper and
the Parakeet models); a row it does not serve is the ``unserved_model`` fixture's, one served row
switched off. A value saved before the upgrade (the deployment default, an env value, a queued
file's request, a local ASR configuration) that names such a model, or no catalog model at all,
must run as the default model and be shown as it, never reach the engine as a job it refuses.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest
from sqlalchemy.exc import OperationalError

from app.api.endpoints.asr import asr_provider_catalog
from app.api.endpoints.local_models import asr_local_model
from app.core import local_asr_catalog as catalog
from app.core.constants.asr import ASR_MODEL_REPLACEMENT_RECORD_KEY
from app.core.exceptions import InvalidInputError
from app.services.local_models import catalog_profile
from app.services.local_models import model_choice
from app.services.local_models import model_replacement
from tests.fixtures.unserved_model import UNSERVED_MODEL

NO_DB = cast(Any, None)
CRISPER = "nyrahealth/faster_CrisperWhisper"
DISCOVERED = [
    {"short_name": "large-v3-turbo", "repo_id": "a", "downloaded": True},
    {"short_name": UNSERVED_MODEL, "repo_id": "b", "downloaded": True},
    {"short_name": "medium", "repo_id": "c", "downloaded": True},
]


@pytest.fixture(autouse=True)
def _self_hosted(monkeypatch):
    monkeypatch.setattr(catalog_profile, "catalog_profile", lambda _db=None: "self_hosted")


def test_the_engine_serves_the_whisper_family_crisperwhisper_and_the_parakeet_models():
    served = {m.id for m in catalog.offered_models("self_hosted")}
    assert served == {
        *catalog.WHISPER_OFFERED,
        "large-v3-turbo",
        CRISPER,
        "parakeet-tdt-0.6b-v3",
        "parakeet-tdt-0.6b-v2",
        "parakeet-tdt-ctc-110m",
    }
    assert served == {m.id for m in catalog.LOCAL_ASR_MODELS}, "every catalog row is served"
    assert catalog.DEFAULT_MODEL_ID == "large-v3-turbo"


@pytest.mark.usefixtures("unserved_model")
@pytest.mark.parametrize("name", [UNSERVED_MODEL, "whisper-large-v1", "org/custom-ct2", ""])
def test_a_name_the_engine_does_not_serve_reads_as_the_default(name):
    assert catalog.served_model_id(name) == "large-v3-turbo"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("large-v3-turbo", "large-v3-turbo"),
        ("whisper-large-v3-turbo", "large-v3-turbo"),
        ("parakeet-tdt-0.6b-v2", "parakeet-tdt-0.6b-v2"),
        ("parakeet-tdt-0_6b-v3", "parakeet-tdt-0.6b-v3"),
        ("medium.en", "medium.en"),
        ("whisper-distil-large-v3", "distil-large-v3"),
        ("turbo", "large-v3-turbo"),
        ("large", "large-v3"),
        ("crisperwhisper", CRISPER),
        ("whisper-crisperwhisper", CRISPER),
    ],
)
def test_a_served_name_reads_as_its_catalog_id(name, expected):
    assert catalog.served_model_id(name) == expected


@pytest.mark.usefixtures("unserved_model")
def test_the_deployment_default_from_the_environment_reads_as_a_served_model(monkeypatch):
    from app.db import session_utils
    from app.services.transcription.config import TranscriptionConfig

    def no_database():
        raise OperationalError("SELECT", {}, Exception("down"))

    monkeypatch.setattr(session_utils, "session_scope", no_database)
    monkeypatch.setattr("app.core.config.settings.WHISPER_MODEL", UNSERVED_MODEL)
    assert TranscriptionConfig._resolve_model_name() == "large-v3-turbo"


@pytest.mark.usefixtures("unserved_model")
@pytest.mark.parametrize(
    ("model", "code"),
    [(UNSERVED_MODEL, "local_model_not_served"), ("x/y", "unknown_local_model")],
)
def test_a_local_asr_configuration_names_only_an_offered_model(model, code):
    with pytest.raises(InvalidInputError) as err:
        model_choice.require_offered_local_model(model)
    assert cast(dict, err.value.detail)["code"] == code
    assert (
        model_choice.require_offered_local_model("parakeet-tdt-0.6b-v3") == "parakeet-tdt-0.6b-v3"
    )


def _stub_active(monkeypatch, stored: str | None, record: dict | None) -> None:
    monkeypatch.setattr(
        asr_local_model,
        "find_system_setting",
        lambda _db, _key: SimpleNamespace(value=stored) if stored else None,
    )
    monkeypatch.setattr(
        "app.services.asr.model_discovery.served_local_models", lambda: list(DISCOVERED)
    )
    raw = json.dumps(record) if record is not None else None
    monkeypatch.setattr(
        model_replacement.system_settings_service,
        "get_setting",
        lambda _db, key, default=None: raw if key == ASR_MODEL_REPLACEMENT_RECORD_KEY else default,
    )


@pytest.mark.usefixtures("unserved_model")
def test_the_active_model_is_what_the_engine_runs_and_names_the_stored_one(monkeypatch):
    _stub_active(monkeypatch, UNSERVED_MODEL, None)
    body = asr_local_model.get_active_local_model(db=NO_DB, current_user=cast(Any, None))
    assert body["active_model"] == "large-v3-turbo"
    assert body["model_info"]["display_name"] == "Large V3 Turbo"
    assert body["model_replacement"] == {
        "replaced_model": UNSERVED_MODEL,
        "source": "configuration",
    }
    assert [m["short_name"] for m in body["available_models"]] == ["large-v3-turbo", "medium"]


def test_the_upgrade_notice_shows_until_it_is_dismissed(monkeypatch):
    _stub_active(
        monkeypatch, "large-v3-turbo", {"local_model": "large-v2", "notice_dismissed": False}
    )
    body = asr_local_model.get_active_local_model(db=NO_DB, current_user=cast(Any, None))
    assert body["model_replacement"] == {"replaced_model": "large-v2", "source": "upgrade"}

    _stub_active(
        monkeypatch, "large-v3-turbo", {"local_model": "large-v2", "notice_dismissed": True}
    )
    body = asr_local_model.get_active_local_model(db=NO_DB, current_user=cast(Any, None))
    assert body["model_replacement"] is None


def test_dismissing_marks_the_record_and_keeps_it(monkeypatch):
    record = {
        "local_model": "medium",
        "user_asr_settings": {"7": "tiny.en"},
        "notice_dismissed": False,
    }
    _stub_active(monkeypatch, None, record)
    written: list[tuple[str, str]] = []
    monkeypatch.setattr(
        model_replacement.system_settings_service,
        "set_setting",
        lambda _db, key, value, description=None: written.append((key, value)),
    )
    model_replacement.dismiss_notice(NO_DB)
    assert len(written) == 1
    key, value = written[0]
    assert key == ASR_MODEL_REPLACEMENT_RECORD_KEY
    assert json.loads(value) == {**record, "notice_dismissed": True}


def test_dismissing_without_a_replaced_default_writes_nothing(monkeypatch):
    _stub_active(monkeypatch, None, {"local_model": None, "notice_dismissed": False})
    monkeypatch.setattr(
        model_replacement.system_settings_service,
        "set_setting",
        lambda *_a, **_k: pytest.fail("nothing to dismiss"),
    )
    model_replacement.dismiss_notice(NO_DB)


@pytest.mark.usefixtures("unserved_model")
def test_the_downloaded_model_list_holds_only_offered_models(monkeypatch):
    monkeypatch.setattr(
        "app.services.asr.model_discovery.served_local_models", lambda: list(DISCOVERED)
    )
    body = asr_provider_catalog.get_local_models(current_user=cast(Any, None), db=NO_DB)
    assert [m["short_name"] for m in body["models"]] == ["large-v3-turbo", "medium"]
