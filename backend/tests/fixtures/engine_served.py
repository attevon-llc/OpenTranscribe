"""What the engine serves, for tests that choose a local model: no engine is asked.

``engine_serves`` replaces ``engine_install.served_engine_ids`` (the one read of the engine's
``loaded_models``) with a set the test fills: ``serve(engine_serves, "large-v3")`` makes a catalog
model selectable. ``engine_unreachable`` makes the engine unanswerable. ``model_engine`` stands in
for the engine's model-set admin calls (``ListModelSets``, ``InstallModelSet``,
``CancelModelInstall``, ``UninstallModelSet``, ``SetModelPrecision``) and records what it was
asked.
"""

from __future__ import annotations

import pytest

from app.core import local_asr_catalog
from app.engine_client._gen import engine_pb2 as pb
from app.services.local_models import engine_install


def serve(served: set[str], *model_ids: str) -> None:
    """Add the engine ids of catalog models (ids or aliases) to ``served``."""
    for model_id in model_ids:
        entry = local_asr_catalog.find(model_id)
        assert entry is not None, model_id
        served.add(entry.engine_id)


@pytest.fixture
def engine_serves(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """The engine ids the engine serves; empty until a test adds some."""
    served: set[str] = set()
    monkeypatch.setattr(engine_install, "served_engine_ids", lambda: frozenset(served))
    monkeypatch.setattr(engine_install, "refresh_served", lambda: None)
    return served


@pytest.fixture
def engine_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine cannot be asked what it serves."""
    monkeypatch.setattr(engine_install, "served_engine_ids", lambda: None)
    monkeypatch.setattr(engine_install, "refresh_served", lambda: None)


class FakeModelEngine:
    """The admin calls of one engine: its sets, what it was asked, and what it refuses with
    (``refuse`` every call, ``install_refusal`` only ``InstallModelSet``, ``uninstall_refusal``
    only ``UninstallModelSet``, ``precision_refusal`` only ``SetModelPrecision``)."""

    def __init__(self, sets: list[pb.ModelSetStatus] | None = None) -> None:
        self.sets = sets or []
        self.installs: list[str] = []
        self.cancels: list[str] = []
        self.refuse: Exception | None = None
        self.install_refusal: Exception | None = None
        self.uninstalls: list[str] = []
        self.uninstall_refusal: Exception | None = None
        self.installing: set[str] = set()
        self.precisions: list[tuple[str, int]] = []
        self.precision_refusal: Exception | None = None

    def list_model_sets(self) -> pb.ListModelSetsResponse:
        if self.refuse is not None:
            raise self.refuse
        return pb.ListModelSetsResponse(sets=self.sets)

    def install_model_set(self, name: str) -> pb.InstallModelSetResponse:
        self.installs.append(name)
        refusal = self.install_refusal or self.refuse
        if refusal is not None:
            raise refusal
        return pb.InstallModelSetResponse(
            job=pb.ModelInstallJob(
                phase=pb.MODEL_INSTALL_PHASE_PULLING, bytes_done=0, bytes_total=4 * 1024**3
            )
        )

    def cancel_model_install(self, name: str) -> bool:
        self.cancels.append(name)
        if self.refuse is not None:
            raise self.refuse
        return name in self.installing

    def set_model_precision(self, name: str, precision: int) -> pb.SetModelPrecisionResponse:
        self.precisions.append((name, precision))
        refusal = self.precision_refusal or self.refuse
        if refusal is not None:
            raise refusal
        return pb.SetModelPrecisionResponse(
            job=pb.ModelInstallJob(phase=pb.MODEL_INSTALL_PHASE_EXPORTING, step_total=400)
        )

    def uninstall_model_set(self, name: str) -> bool:
        self.uninstalls.append(name)
        refusal = self.uninstall_refusal or self.refuse
        if refusal is not None:
            raise refusal
        return True


@pytest.fixture
def model_engine(monkeypatch: pytest.MonkeyPatch) -> FakeModelEngine:
    """The engine the model library installs through, as a recorder."""
    fake = FakeModelEngine()
    monkeypatch.setattr(engine_install.engine_client, "models_client", lambda: fake)
    return fake


@pytest.fixture
def local_models_audit(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """The audit events the local-models admin routes log, captured instead of written."""
    from app.api.endpoints.local_models import local_models

    captured: list[dict] = []
    monkeypatch.setattr(local_models.audit_logger, "log", lambda **kw: captured.append(kw))
    return captured


@pytest.fixture
def local_models_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the local-models routes' surroundings: active model ``base``, no streaming engine."""
    from app.api.endpoints.local_models import local_models
    from app.services.live import engine_pick
    from app.services.live.engine_pick import LiveCapacity

    monkeypatch.setattr(local_models, "_active_model", lambda: "base")
    no_streaming = LiveCapacity("e", 2, ("parakeet", "whisper"))
    monkeypatch.setattr(engine_pick, "read_live_capacities", lambda: (no_streaming,))
