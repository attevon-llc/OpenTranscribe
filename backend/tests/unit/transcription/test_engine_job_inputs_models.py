"""``engine_job._job_inputs`` sends exactly what ``asr_models`` decides (D-062 review A6).

The routing table itself is pinned in ``test_engine_routing.py``; this pins the wiring, so a
request built with its own ``allow_reroute`` or model fields fails here.
"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from app.tasks.transcription import engine_task
from app.tasks.transcription.context import TranscriptionContext
from app.tasks.transcription.engine_routing import EngineRoute

pytestmark = pytest.mark.unit


class _Snapshot:
    def __init__(self, model_name: str) -> None:
        self._model_name = model_name

    def to_snapshot(self) -> dict:
        return {"model_name": self._model_name}


@pytest.fixture
def no_database(monkeypatch):
    """Every read ``_job_inputs`` makes, answered without a database."""
    media = SimpleNamespace(
        storage_path="user_1/file.mp3", audio_stream_index=None, duration=10.0, waveform_data=None
    )
    for name, value in {
        "_build_stage_overrides": lambda ctx, pre: {},
        "_build_engine_config": lambda overrides: _Snapshot("small"),
        "session_scope": nullcontext,
        "require_file": lambda db, file_id: media,
        "user_public_uuid": lambda db, user_id: "0f8fad5b-d9cb-469f-a165-70867728950e",
        "get_deployment_verbatim_fillers": lambda db: False,
        "require_offered": lambda entry, db: None,
        "require_accepted": lambda db, entry: None,
        "catalog_profile": lambda db: "self_hosted",
    }.items():
        monkeypatch.setattr(engine_task, name, value)
    monkeypatch.setattr(
        engine_task.BoundarySmoothingConfig, "from_db_env", classmethod(lambda cls, db: cls())
    )


CTX = TranscriptionContext(
    task_id="t-1",
    file_id=1,
    file_uuid="c9b1d3e2-1111-2222-3333-444455556666",
    user_id=1,
    file_path="user_1/file.mp3",
    file_name="file.mp3",
    content_type="audio/mpeg",
)


@pytest.mark.parametrize("family", ["whisper", "auto", "parakeet"])
def test_the_request_carries_what_asr_models_decides(no_database, family):
    route = EngineRoute(family=family)
    inputs = engine_task._job_inputs(CTX, {}, route)
    decided = engine_task.asr_models(route, "small")
    assert (inputs.model, inputs.whisper_model, inputs.allow_reroute) == (
        decided.model,
        decided.whisper_model,
        decided.allow_reroute,
    )


def test_a_whisper_job_never_reroutes_its_chosen_size(no_database):
    inputs = engine_task._job_inputs(CTX, {}, EngineRoute(family="whisper"))
    assert (inputs.model, inputs.allow_reroute) == ("whisper-small", False)


def test_only_a_job_on_the_deployments_choice_says_so(no_database):
    """``deployment_choice`` marks the model the engine keeps loaded: a job that runs the
    deployment's model says so, a model named for the file never does."""
    default = engine_task._job_inputs(CTX, {}, EngineRoute(family="whisper"))
    named = engine_task._job_inputs(
        CTX, {"whisper_model": "medium"}, EngineRoute(family="whisper", explicit_model=True)
    )
    assert default.deployment_choice is True
    assert named.deployment_choice is False
