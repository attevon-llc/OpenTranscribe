"""The model library's install goes through the engine (``services/local_models/engine_install``).

A fake engine client (``fixtures.engine_served.model_engine``) stands in for ``AdminService.ListModelSets`` / ``InstallModelSet`` /
``CancelModelInstall``: the assertions are on the set the engine was asked for, on how its job
states and failures read in the API, on how its refusals map to HTTP codes, and on the library
listing built from them. No engine, database or network.
"""

from __future__ import annotations

from typing import Any
from typing import cast

import pytest

from app.api.endpoints.local_models import local_models
from app.core import local_asr_catalog as catalog
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.errors import EngineInternalError
from app.engine_client.errors import EnginePreconditionError
from app.engine_client.errors import EngineUnavailableError
from app.services.local_models import engine_install
from app.services.local_models import live_streaming_catalog

NO_DB = cast(Any, None)
NO_USER = cast(Any, None)
GIB = 1024**3


def _status(name: str, **fields: Any) -> pb.ModelSetStatus:
    return pb.ModelSetStatus(name=name, **fields)


def test_each_model_is_installed_as_its_manifest_set():
    tiny_en = catalog.get("tiny.en")
    parakeet = catalog.get("parakeet-tdt-ctc-110m")
    streaming = live_streaming_catalog.STREAMING_MODELS[0]
    assert tiny_en is not None and parakeet is not None
    assert engine_install.set_name(tiny_en) == "whisper-tiny.en-native"
    assert engine_install.set_name(parakeet) == "parakeet-tdt-ctc-110m"
    assert engine_install.set_name(streaming) == streaming.id


def test_every_offered_model_names_a_set_the_engine_manifest_pins():
    import tomllib
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / "engine/models/manifest.toml"
    pinned = set(tomllib.loads(path.read_text(encoding="utf-8"))["sets"])
    models: tuple[engine_install.Installable, ...] = (
        *catalog.offered_models("self_hosted"),
        *live_streaming_catalog.STREAMING_MODELS,
    )
    named = {m.id: engine_install.set_name(m) for m in models}

    assert len(named) > 20, "the catalog offers the Whisper family, Parakeet and streaming models"
    assert {m: s for m, s in named.items() if s not in pinned} == {}


@pytest.mark.parametrize(
    ("phase", "failure", "status", "code"),
    [
        (pb.MODEL_INSTALL_PHASE_PULLING, 0, "pulling", None),
        (pb.MODEL_INSTALL_PHASE_EXPORTING, 0, "exporting", None),
        (pb.MODEL_INSTALL_PHASE_INSTALLED, 0, "installed", None),
        (pb.MODEL_INSTALL_PHASE_CANCELLED, 0, "cancelled", None),
        (
            pb.MODEL_INSTALL_PHASE_FAILED,
            pb.MODEL_INSTALL_FAILURE_MISMATCH,
            "failed",
            "install_hash_mismatch",
        ),
        (pb.MODEL_INSTALL_PHASE_FAILED, pb.MODEL_INSTALL_FAILURE_DISK_FULL, "failed", "disk_full"),
        (
            pb.MODEL_INSTALL_PHASE_FAILED,
            pb.MODEL_INSTALL_FAILURE_NOT_WRITABLE,
            "failed",
            "models_dir_not_writable",
        ),
        (pb.MODEL_INSTALL_PHASE_FAILED, 0, "failed", "install_failed"),
    ],
)
def test_an_engine_job_reads_as_a_status_and_a_translatable_code(phase, failure, status, code):
    job = pb.ModelInstallJob(
        phase=phase, failure=failure, bytes_done=GIB, bytes_total=4 * GIB, message="/models/x: EIO"
    )
    state = engine_install.install_state("tiny.en", job)
    assert (state.status, state.error_code) == (status, code)
    assert state.percent == 25.0
    assert "/models" not in state.model_dump_json(), "the engine's message never reaches the wire"


def test_every_engine_failure_kind_has_a_code():
    kinds = {
        v.number for v in pb.ModelInstallFailure.DESCRIPTOR.values if v.number
    }  # UNSPECIFIED is not a failure
    assert kinds == set(engine_install.FAILURE_CODES)


def test_start_asks_the_engine_for_the_models_set(model_engine):
    entry = catalog.get("tiny.en")
    assert entry is not None
    state = engine_install.start(entry)
    assert model_engine.installs == ["whisper-tiny.en-native"]
    assert (state.model_id, state.status, state.bytes_total) == ("tiny.en", "pulling", 4 * GIB)


@pytest.mark.parametrize(
    ("reason", "status_code", "code"),
    [
        ("LICENCE_NOT_ACCEPTED", 409, "licence_not_accepted"),
        ("MODEL_NOT_OFFERED", 403, "model_not_offered_in_profile"),
        ("INSTALL_IN_PROGRESS", 409, "model_install_in_progress"),
        ("UNKNOWN_FEATURE", 503, "engine_unavailable"),
    ],
)
def test_an_engine_refusal_maps_to_a_status_and_code(model_engine, reason, status_code, code):
    model_engine.refuse = EnginePreconditionError("no", status="FAILED_PRECONDITION", reason=reason)
    entry = catalog.get("tiny.en")
    assert entry is not None
    with pytest.raises(engine_install.InstallRefusedError) as refused:
        engine_install.start(entry)
    assert (refused.value.status_code, refused.value.code) == (status_code, code)
    assert code in engine_install.ERROR_MESSAGES


def test_an_engine_that_cannot_be_asked_has_no_sets(model_engine):
    model_engine.refuse = EngineUnavailableError("down", status="UNAVAILABLE")
    assert engine_install.read_sets() is None


def test_cancel_names_the_set_and_reports_whether_it_was_installing(model_engine):
    entry = catalog.get("tiny.en")
    assert entry is not None
    assert engine_install.cancel(entry) is False
    model_engine.installing.add("whisper-tiny.en-native")
    assert engine_install.cancel(entry) is True
    assert model_engine.cancels == ["whisper-tiny.en-native"] * 2


def test_uninstall_names_the_set_and_drops_the_cached_served_models(model_engine, monkeypatch):
    refreshed: list[bool] = []
    monkeypatch.setattr(engine_install, "refresh_served", lambda: refreshed.append(True))
    entry = catalog.get("tiny.en")
    assert entry is not None

    assert engine_install.uninstall(entry) is True

    assert model_engine.uninstalls == ["whisper-tiny.en-native"]
    assert refreshed == [True]


@pytest.mark.parametrize(
    ("reason", "status_code", "code"),
    [
        ("MODEL_IN_USE", 409, "local_model_in_use"),
        ("MODEL_REQUIRED", 409, "local_model_required"),
        ("INSTALL_IN_PROGRESS", 409, "model_install_in_progress"),
        ("MODEL_STORE_NOT_WRITABLE", 409, "local_model_store_read_only"),
        ("UNKNOWN_FEATURE", 503, "engine_unavailable"),
    ],
)
def test_an_engine_refusal_to_remove_maps_to_a_status_and_code(
    model_engine, reason, status_code, code
):
    model_engine.uninstall_refusal = EnginePreconditionError(
        "no", status="FAILED_PRECONDITION", reason=reason
    )
    entry = catalog.get("tiny.en")
    assert entry is not None
    with pytest.raises(engine_install.InstallRefusedError) as refused:
        engine_install.uninstall(entry)
    assert (refused.value.status_code, refused.value.code) == (status_code, code)
    assert code in engine_install.ERROR_MESSAGES


@pytest.fixture
def library(monkeypatch):
    monkeypatch.setattr(local_models, "_active_model", lambda: "large-v3-turbo")
    monkeypatch.setattr(local_models, "refuse_on_lite", lambda _code: None)
    monkeypatch.setattr(
        local_models.catalog_profile, "catalog_profile", lambda _db=None: "self_hosted"
    )
    monkeypatch.setattr(
        local_models.licence_acceptance,
        "accepted_map",
        lambda _db, entries: {e.id: False for e in entries if e.acceptance_required},
    )
    monkeypatch.setattr(local_models.streaming_models, "_served_sets", lambda: None)


@pytest.mark.usefixtures("library")
def test_the_library_shows_the_engines_install_state_of_each_model(model_engine):
    model_engine.sets = [
        _status(
            "whisper-large-v3-turbo-native",
            state=pb.MODEL_SET_STATE_INSTALLED,
            served=True,
        ),
        _status(
            "whisper-tiny.en-native",
            state=pb.MODEL_SET_STATE_NOT_INSTALLED,
            job=pb.ModelInstallJob(
                phase=pb.MODEL_INSTALL_PHASE_PULLING, bytes_done=10, bytes_total=40
            ),
        ),
        _status("whisper-base-native", state=pb.MODEL_SET_STATE_INSTALLED, served=False),
        _status(
            "whisper-small-native",
            state=pb.MODEL_SET_STATE_NOT_INSTALLED,
            job=pb.ModelInstallJob(
                phase=pb.MODEL_INSTALL_PHASE_FAILED,
                failure=pb.MODEL_INSTALL_FAILURE_DOWNLOAD,
            ),
        ),
        _status(
            "nemotron-speech-streaming-en-0_6b",
            state=pb.MODEL_SET_STATE_INSTALLED,
        ),
    ]
    response = local_models.list_local_models(db=NO_DB, current_user=NO_USER)
    rows = {m.id: m for m in response.models}

    assert response.engine_reachable is True
    assert response.installing == "tiny.en"
    assert (rows["large-v3-turbo"].installed, rows["large-v3-turbo"].served) == (True, True)
    assert rows["tiny.en"].install is not None and rows["tiny.en"].install.percent == 25.0
    assert (rows["base"].installed, rows["base"].served) == (True, False)
    small = rows["small"].install
    assert small is not None and (small.status, small.error_code) == (
        "failed",
        "install_download_failed",
    )
    assert (rows["medium"].installed, rows["medium"].install) == (False, None)
    streaming = {s.id: s for s in response.streaming_models}
    assert streaming["nemotron-speech-streaming-en-0_6b"].installed is True
    assert streaming["nemotron-3_5-asr-streaming-0_6b"].installed is False


@pytest.mark.usefixtures("library")
def test_the_library_says_when_the_engine_cannot_be_asked(model_engine):
    model_engine.refuse = EngineUnavailableError("down", status="UNAVAILABLE")
    response = local_models.list_local_models(db=NO_DB, current_user=NO_USER)
    assert response.engine_reachable is False
    assert response.installing is None
    assert not any(m.installed or m.served for m in response.models)


class _CachingClient:
    """An engine client whose served models were cached before a set finished installing."""

    def __init__(self, cached: set[str], now: set[str]) -> None:
        self.answer, self.now = frozenset(cached), frozenset(now)
        self.invalidated = 0

    def served_models(self) -> frozenset[str]:
        return self.answer

    def invalidate(self) -> None:
        self.invalidated += 1
        self.answer = self.now


def test_a_model_served_since_the_cached_answer_is_asked_about_again(monkeypatch):
    tiny_en = catalog.get("tiny.en")
    assert tiny_en is not None
    client = _CachingClient(cached=set(), now={tiny_en.engine_id})
    monkeypatch.setattr(engine_install.engine_client, "get_client", lambda: client)

    assert engine_install.is_served(tiny_en)
    assert client.invalidated == 1


def test_a_cached_served_model_is_not_asked_about_again(monkeypatch):
    tiny_en = catalog.get("tiny.en")
    small = catalog.get("small")
    assert tiny_en is not None and small is not None
    client = _CachingClient(cached={tiny_en.engine_id}, now={tiny_en.engine_id})
    monkeypatch.setattr(engine_install.engine_client, "get_client", lambda: client)

    assert engine_install.is_served(tiny_en)
    assert client.invalidated == 0
    assert not engine_install.is_served(small)
    assert client.invalidated == 1


def test_a_removal_the_engine_rolled_back_is_its_own_code_not_engine_unavailable(model_engine):
    """The engine answers INTERNAL and serves the model again; the admin is not told it is down."""
    model_engine.uninstall_refusal = EngineInternalError("removing x", status="INTERNAL")
    entry = catalog.get("tiny.en")
    assert entry is not None
    with pytest.raises(engine_install.InstallRefusedError) as refused:
        engine_install.uninstall(entry)
    assert (refused.value.status_code, refused.value.code) == (500, "local_model_remove_failed")
    assert refused.value.code in engine_install.ERROR_MESSAGES
