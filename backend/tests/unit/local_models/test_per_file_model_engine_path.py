"""A per-file local model on the engine path: any model the engine serves now (#366 P4).

Any offered catalog model the engine serves (its set installed and loaded) is honoured: a served
Parakeet id is accepted and reaches the request options, an unknown id is a 400
``unknown_local_model``, a catalog model no runtime of the engine serves a 400
``local_model_not_served`` (never a job the engine refuses later) and a model the engine does not
serve now (not installed, or installed since it started) a 409 ``local_model_not_installed``.
"""

from __future__ import annotations

from typing import Any
from typing import cast
from unittest.mock import MagicMock

import pytest

from app.core.exceptions import ConflictError
from app.core.exceptions import InvalidInputError
from app.services.local_models import engine_install
from app.services.local_models import model_choice as choice

PARAKEET = "parakeet-tdt-0.6b-v3"


@pytest.fixture(autouse=True)
def _self_hosted_profile(monkeypatch):
    """The profile is read from the database; these tests are about the model rules."""
    from app.services.local_models import catalog_profile

    monkeypatch.setattr(catalog_profile, "catalog_profile", lambda _db=None: "self_hosted")


@pytest.fixture
def engine_path(monkeypatch):
    monkeypatch.setattr(
        "app.engine_client.health.engine_backend_active", lambda base_url=None: True
    )


def _downloaded(monkeypatch, *, complete: bool) -> None:
    """The engine serves every catalog model (``complete``) or none."""
    from app.core import local_asr_catalog

    served = (
        frozenset(m.engine_id for m in local_asr_catalog.LOCAL_ASR_MODELS)
        if complete
        else frozenset()
    )
    monkeypatch.setattr(engine_install, "served_engine_ids", lambda: served)


def test_a_downloaded_parakeet_model_is_accepted(engine_path, monkeypatch):
    _downloaded(monkeypatch, complete=True)
    assert choice.require_servable_whisper_model(PARAKEET, MagicMock()) == PARAKEET


@pytest.mark.usefixtures("unserved_model")
@pytest.mark.parametrize("model", ["large-v1", "whisper-large-v1"])
def test_a_downloaded_model_the_engine_does_not_serve_is_a_400(engine_path, monkeypatch, model):
    """Even with its files on disk: the engine would refuse the job at transcription time."""
    _downloaded(monkeypatch, complete=True)
    with pytest.raises(InvalidInputError) as caught:
        choice.require_servable_whisper_model(model, MagicMock())
    assert caught.value.status_code == 400
    assert cast(dict[str, Any], caught.value.detail)["code"] == "local_model_not_served"


def test_an_unknown_model_is_a_400(engine_path):
    with pytest.raises(InvalidInputError) as caught:
        choice.require_servable_whisper_model("someone/else-ct2", MagicMock())
    assert caught.value.status_code == 400
    assert cast(dict[str, Any], caught.value.detail)["code"] == "unknown_local_model"


def test_a_model_that_is_not_downloaded_is_a_409(engine_path, monkeypatch):
    _downloaded(monkeypatch, complete=False)
    with pytest.raises(ConflictError) as caught:
        choice.require_servable_whisper_model(PARAKEET, MagicMock())
    assert caught.value.status_code == 409
    assert cast(dict[str, Any], caught.value.detail)["code"] == "local_model_not_installed"


def test_no_model_means_the_users_setting(engine_path):
    assert choice.require_servable_whisper_model(None, MagicMock()) is None


def test_the_alias_reads_and_writes_the_stored_column():
    from app.models import MediaFile

    media = MediaFile()
    media.requested_local_model = PARAKEET
    assert media.requested_whisper_model == PARAKEET


def test_a_chosen_parakeet_model_reaches_the_dispatch_options_and_survives_a_retry():
    from app.models import MediaFile
    from app.tasks.transcription.requested_options import resolve_dispatch_options

    media = MediaFile()
    first = resolve_dispatch_options(
        media,
        reuse_requested_options=False,
        whisper_model=PARAKEET,
        disable_diarization=None,
    )
    assert first.whisper_model == PARAKEET
    assert media.requested_local_model == PARAKEET

    retry = resolve_dispatch_options(
        media,
        reuse_requested_options=True,
        whisper_model=None,
        disable_diarization=None,
    )
    assert retry.whisper_model == PARAKEET


@pytest.mark.usefixtures("unserved_model")
@pytest.mark.parametrize("stored", ["large-v1", "someone/else-ct2"])
def test_a_retry_replays_a_stored_model_the_engine_does_not_serve_as_the_default(stored):
    """A request an older release stored is read as the model the engine runs, and re-stored."""
    from app.models import MediaFile
    from app.tasks.transcription.requested_options import resolve_dispatch_options

    media = MediaFile()
    media.requested_local_model = stored
    retry = resolve_dispatch_options(
        media,
        reuse_requested_options=True,
        whisper_model=None,
        disable_diarization=None,
    )
    assert retry.whisper_model == "large-v3-turbo"
    assert media.requested_local_model == "large-v3-turbo"


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("base.en", "base.en"),
        ("medium", "medium"),
        ("large-v3", "large-v3"),
        ("distil-large-v3.5", "distil-large-v3.5"),
        ("turbo", "large-v3-turbo"),
        ("crisperwhisper", "nyrahealth/faster_CrisperWhisper"),
    ],
)
def test_a_downloaded_model_of_the_whisper_family_is_accepted(
    engine_path, monkeypatch, model, expected
):
    """Every Whisper model the engine serves on demand is a valid per-file choice."""
    _downloaded(monkeypatch, complete=True)
    assert choice.require_servable_whisper_model(model, MagicMock()) == expected


def test_a_retry_replays_a_stored_whisper_model_the_engine_serves_as_itself():
    from app.models import MediaFile
    from app.tasks.transcription.requested_options import resolve_dispatch_options

    media = MediaFile()
    media.requested_local_model = "medium.en"
    retry = resolve_dispatch_options(
        media,
        reuse_requested_options=True,
        whisper_model=None,
        disable_diarization=None,
    )
    assert retry.whisper_model == "medium.en"
