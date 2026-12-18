"""What the engine holds of each local model, and the install the model library starts through it.

The engine serves models only from its own models directory, where each model is a pinned set of
``engine/models/manifest.toml``. The engine installs a set itself (``AdminService.InstallModelSet``,
feature ``admin.models``): it downloads the files at the pinned revision, checks every sha256,
converts or exports what the set needs and verifies it, the steps ``scripts/ops/download-models.sh``
runs. This module asks it what is installed (``ListModelSets``), starts and stops an install, and
maps the engine's answers to the codes the SPA translates. Nothing here downloads a file. The
precision a native Whisper set is served at is ``model_precision``'s.

The engine serves a Whisper or Parakeet set it installed as soon as the set verifies; a live
streaming set from its next start. Removing an optional set (``UninstallModelSet``) withdraws its
model from the engine first, then deletes its files. "Served" is read from ``CapacityResponse.loaded_models``
(``EngineClient.served_models``, cached), read again before a model is refused as not served.
"""

from __future__ import annotations

import logging

from app.core.local_asr_catalog import LocalAsrModel
from app.engine_client import client as engine_client
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.errors import EngineError
from app.schemas.local_models import InstallStatus
from app.schemas.local_models import LocalModelInstallState
from app.services.local_models.live_streaming_catalog import StreamingModel

logger = logging.getLogger(__name__)

Installable = LocalAsrModel | StreamingModel

# One fixed sentence per code an endpoint answers with. The UI renders its own translated text
# from the code; an engine's message (which can quote paths and URLs) never leaves the server log.
ERROR_MESSAGES: dict[str, str] = {
    "unknown_local_model": "This model is not in the list of supported local models.",
    "licence_not_accepted": "The licence of this model has not been accepted.",
    "licence_version_changed": "The licence changed since it was shown. Reload and read it again.",
    "downloads_disabled_offline": "Downloads are disabled because this deployment is offline.",
    "engine_unavailable": "The transcription engine could not be asked. Try again shortly.",
    "model_install_in_progress": "Another model is installing. Wait for it or cancel it.",
    "local_model_already_installed": "This model is already installed.",
    "no_model_install": "This model is not installing.",
    "model_not_offered_in_profile": "This deployment's model profile does not offer this model.",
    "licence_not_recorded": "The licence acceptance could not be recorded. Try again shortly.",
    "local_model_active": "This model is the active model. Choose another model first.",
    "local_model_required": "This model is part of every installation and cannot be removed.",
    "local_model_in_use": "The engine is using this model. Try again once its work is done.",
    "local_model_store_read_only": (
        "This model's files are on read-only storage, so it cannot be removed. "
        "It stays installed and in use."
    ),
    "local_model_remove_failed": (
        "The model's files could not be removed. It stays installed and in use. "
        "The engine's log has the reason."
    ),
    "local_model_not_installed": "This model is not installed. Install it first.",
    "precision_unsupported": "The engine cannot serve this model at that precision.",
}

_STATUS: dict[int, InstallStatus] = {
    pb.MODEL_INSTALL_PHASE_PULLING: "pulling",
    pb.MODEL_INSTALL_PHASE_CONVERTING: "converting",
    pb.MODEL_INSTALL_PHASE_EXPORTING: "exporting",
    pb.MODEL_INSTALL_PHASE_VERIFYING: "verifying",
    pb.MODEL_INSTALL_PHASE_INSTALLED: "installed",
    pb.MODEL_INSTALL_PHASE_FAILED: "failed",
    pb.MODEL_INSTALL_PHASE_CANCELLED: "cancelled",
}

# The engine's failure kinds as the codes the SPA translates.
FAILURE_CODES: dict[int, str] = {
    pb.MODEL_INSTALL_FAILURE_DOWNLOAD: "install_download_failed",
    pb.MODEL_INSTALL_FAILURE_MISMATCH: "install_hash_mismatch",
    pb.MODEL_INSTALL_FAILURE_LICENCE: "licence_not_accepted",
    pb.MODEL_INSTALL_FAILURE_DISK_FULL: "disk_full",
    pb.MODEL_INSTALL_FAILURE_NOT_WRITABLE: "models_dir_not_writable",
    pb.MODEL_INSTALL_FAILURE_CONVERT: "install_convert_failed",
    pb.MODEL_INSTALL_FAILURE_OTHER: "install_failed",
}

ACTIVE_STATUSES: frozenset[str] = frozenset({"pulling", "converting", "exporting", "verifying"})

# A refusal of InstallModelSet (its ErrorReason) as the HTTP status and code the API answers.
_REFUSALS: dict[str, tuple[int, str]] = {
    "LICENCE_NOT_ACCEPTED": (409, "licence_not_accepted"),
    "MODEL_NOT_OFFERED": (403, "model_not_offered_in_profile"),
    "INSTALL_IN_PROGRESS": (409, "model_install_in_progress"),
}


# A refusal of UninstallModelSet (its ErrorReason) as the HTTP status and code the API answers.
_REMOVAL_REFUSALS: dict[str, tuple[int, str]] = {
    "MODEL_IN_USE": (409, "local_model_in_use"),
    "MODEL_REQUIRED": (409, "local_model_required"),
    "INSTALL_IN_PROGRESS": (409, "model_install_in_progress"),
    "MODEL_STORE_NOT_WRITABLE": (409, "local_model_store_read_only"),
}
_REMOVAL_FAILED = (500, "local_model_remove_failed")


class InstallRefusedError(Exception):
    """The install was not started: an HTTP status and one of :data:`ERROR_MESSAGES`' codes."""

    def __init__(self, status_code: int, code: str) -> None:
        """Record the HTTP status and the code the API answers with."""
        super().__init__(code)
        self.status_code = status_code
        self.code = code


def set_name(model: Installable) -> str:
    """The manifest set holding ``model``.

    ``<engine id>-native`` for a Whisper model the native runtime exports, else the engine id (a
    Parakeet model, a streaming model).
    """
    if isinstance(model, LocalAsrModel) and model.native_source is not None:
        return f"{model.engine_id}-native"
    return model.engine_id


def read_sets() -> dict[str, pb.ModelSetStatus] | None:
    """Every set the engine knows, by name; ``None`` when the engine cannot be asked."""
    try:
        reply = engine_client.models_client().list_model_sets()
    except EngineError as exc:
        logger.warning(
            "The engine's model sets could not be read: %s", type(exc).__name__, exc_info=True
        )
        return None
    return {s.name: s for s in reply.sets}


def is_installed(status: pb.ModelSetStatus | None) -> bool:
    """Whether the engine has the set on disk, verified."""
    return status is not None and status.state == pb.MODEL_SET_STATE_INSTALLED


def install_state(model_id: str, job: pb.ModelInstallJob) -> LocalModelInstallState:
    """One engine job as the API reports it."""
    status = _STATUS.get(job.phase, "failed")
    total = job.bytes_total or None
    if status == "exporting" and job.step_total:
        # An export counts its steps (tensors stored), not bytes.
        percent: float | None = round(100 * min(job.step_done, job.step_total) / job.step_total, 1)
    else:
        percent = round(100 * min(job.bytes_done, total) / total, 1) if total else None
    return LocalModelInstallState(
        model_id=model_id,
        status=status,
        bytes_done=job.bytes_done,
        bytes_total=total,
        percent=percent,
        error_code=FAILURE_CODES.get(job.failure, "install_failed") if status == "failed" else None,
    )


def job_of(model_id: str, status: pb.ModelSetStatus | None) -> LocalModelInstallState | None:
    """The set's install in progress or last ended, or ``None``."""
    if status is None or not status.HasField("job"):
        return None
    return install_state(model_id, status.job)


def served_engine_ids() -> frozenset[str] | None:
    """The engine ids of the models the engine serves now; ``None`` when it cannot be asked.

    Read from ``CapacityResponse.loaded_models``, which the client caches.
    """
    try:
        return engine_client.get_client().served_models()
    except EngineError as exc:
        logger.warning(
            "The engine's served models could not be read: %s", type(exc).__name__, exc_info=True
        )
        return None


def refresh_served() -> None:
    """Forget the cached served models, so the next read asks the engine."""
    engine_client.get_client().invalidate()


def is_served(model: LocalAsrModel) -> bool:
    """Whether the engine serves ``model`` now.

    A model missing from the cached answer is asked about again before it is refused: the engine
    serves a set the moment its install verifies. ``False`` when the engine cannot be asked, so a
    model is never offered on a guess.
    """
    if model.engine_id in (served_engine_ids() or frozenset()):
        return True
    refresh_served()
    return model.engine_id in (served_engine_ids() or frozenset())


def start(model: Installable) -> LocalModelInstallState:
    """Ask the engine to install ``model``.

    Raises:
        InstallRefusedError: The engine refused it, or could not be asked (503 ``engine_unavailable``).
    """
    try:
        reply = engine_client.models_client().install_model_set(set_name(model))
    except EngineError as exc:
        refusal = _REFUSALS.get(exc.reason)
        if refusal is None:
            logger.warning("The engine did not start an install: %s", type(exc).__name__)
            raise InstallRefusedError(503, "engine_unavailable") from None
        raise InstallRefusedError(*refusal) from None
    return install_state(model.id, reply.job)


def cancel(model: Installable) -> bool:
    """Ask the engine to stop installing ``model``; ``False`` when it was not installing.

    Raises:
        InstallRefusedError: 503 ``engine_unavailable`` when the engine cannot be asked.
    """
    try:
        return engine_client.models_client().cancel_model_install(set_name(model))
    except EngineError as exc:
        logger.warning("The engine did not take the cancel: %s", type(exc).__name__)
        raise InstallRefusedError(503, "engine_unavailable") from None


def uninstall(model: Installable) -> bool:
    """Ask the engine to remove ``model``'s set; ``False`` when nothing of it was on disk.

    The engine stops serving the model first, so the cached served models are dropped too.

    Raises:
        InstallRefusedError: The engine refused (the model is in use, part of every install, an
            install is running, or its store is read-only), could not remove the files (500
            ``local_model_remove_failed``; it serves the model again), or could not be asked (503
            ``engine_unavailable``).
    """
    try:
        removed = engine_client.models_client().uninstall_model_set(set_name(model))
    except EngineError as exc:
        refusal = _REMOVAL_REFUSALS.get(exc.reason)
        if refusal is None and exc.status == "INTERNAL":
            # The files could not be removed after all; the engine serves the model again.
            refusal = _REMOVAL_FAILED
        if refusal is None:
            logger.warning("The engine did not remove a model: %s", type(exc).__name__)
            raise InstallRefusedError(503, "engine_unavailable") from None
        raise InstallRefusedError(*refusal) from None
    refresh_served()
    return removed
