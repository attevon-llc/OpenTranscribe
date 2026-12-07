"""A per-file local model on the engine path: any downloaded catalog model (#366 P4).

The Python path can only run its pinned model or the lightweight ones, so it keeps its rule.
Where the engine serves transcription, models load lazily and any catalog model whose files are
in the cache is honoured: a downloaded Parakeet id is accepted and reaches the request options,
an unknown id is a 400 and a model that is not downloaded is a 409.
"""

from __future__ import annotations

from typing import Any
from typing import cast

import pytest

from app.core.exceptions import ConflictError
from app.core.exceptions import InvalidInputError
from app.core.exceptions import UnprocessableInputError
from app.services.local_models import cache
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
        "app.transcription.diar_sidecar_status.engine_backend_active", lambda base_url=None: True
    )


@pytest.fixture
def python_path(monkeypatch):
    monkeypatch.setattr(
        "app.transcription.diar_sidecar_status.engine_backend_active", lambda base_url=None: False
    )
    monkeypatch.setattr(choice, "deployment_model_name", lambda: "large-v3-turbo")


def _downloaded(monkeypatch, *, complete: bool) -> None:
    monkeypatch.setattr(cache, "is_complete", lambda repo_id, required=(): complete)


def test_a_downloaded_parakeet_model_is_accepted(engine_path, monkeypatch):
    _downloaded(monkeypatch, complete=True)
    assert choice.require_servable_whisper_model(PARAKEET) == PARAKEET


def test_a_catalog_alias_resolves_to_the_catalog_id(engine_path, monkeypatch):
    _downloaded(monkeypatch, complete=True)
    assert choice.require_servable_whisper_model("crisperwhisper") == (
        "nyrahealth/faster_CrisperWhisper"
    )


def test_an_unknown_model_is_a_400(engine_path):
    with pytest.raises(InvalidInputError) as caught:
        choice.require_servable_whisper_model("someone/else-ct2")
    assert caught.value.status_code == 400
    assert cast(dict[str, Any], caught.value.detail)["code"] == "unknown_local_model"


def test_a_model_that_is_not_downloaded_is_a_409(engine_path, monkeypatch):
    _downloaded(monkeypatch, complete=False)
    with pytest.raises(ConflictError) as caught:
        choice.require_servable_whisper_model(PARAKEET)
    assert caught.value.status_code == 409
    assert cast(dict[str, Any], caught.value.detail)["code"] == "local_model_not_downloaded"


def test_no_model_means_the_users_setting_on_both_paths(engine_path):
    assert choice.require_servable_whisper_model(None) is None


def test_the_python_path_still_refuses_a_model_it_cannot_swap_in(python_path):
    with pytest.raises(UnprocessableInputError):
        choice.require_servable_whisper_model(PARAKEET)


def test_the_python_path_still_accepts_a_lightweight_model(python_path):
    assert choice.require_servable_whisper_model("base") == "base"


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
        min_speakers=None,
        max_speakers=None,
        num_speakers=None,
        disable_diarization=None,
    )
    assert first.whisper_model == PARAKEET
    assert media.requested_local_model == PARAKEET

    retry = resolve_dispatch_options(
        media,
        reuse_requested_options=True,
        whisper_model=None,
        min_speakers=None,
        max_speakers=None,
        num_speakers=None,
        disable_diarization=None,
    )
    assert retry.whisper_model == PARAKEET
