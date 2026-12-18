"""The weight precision a native Whisper model is served at, chosen from the model library.

The engine lists per model set the precisions it can serve (``ModelSetStatus.precisions``, from its
build and lane: FP16 and, with the INT8 encoder, INT8 on the CUDA lane; FP32 alone on the CPU
lane), the one it serves, and whether a new choice waits for the next load. FP16 is the default;
INT8 is an opt-in whose trade the library discloses before it is chosen, from the one table of
measured trades (:mod:`app.services.local_models.local_asr_precision`). A variant with no row there is "not
measured", never a guessed number. Choosing asks the engine (``SetModelPrecision``), which runs it
as a job like an install (an INT8 export first when there is none on disk).
"""

from __future__ import annotations

import logging

from app.core.local_asr_catalog import LocalAsrModel
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.errors import EngineError
from app.schemas.local_models import LocalModelInstallState
from app.schemas.local_models import Precision
from app.schemas.local_models import PrecisionOption
from app.schemas.local_models import PrecisionTradeOut
from app.services.local_models import engine_install
from app.services.local_models import local_asr_precision

logger = logging.getLogger(__name__)

# A refusal of SetModelPrecision (its ErrorReason) as the HTTP status and code the API answers.
_PRECISION_REFUSALS: dict[str, tuple[int, str]] = {
    "MODEL_NOT_INSTALLED": (409, "local_model_not_installed"),
    "PRECISION_UNSUPPORTED": (422, "precision_unsupported"),
    "MODEL_NOT_OFFERED": (403, "model_not_offered_in_profile"),
    "INSTALL_IN_PROGRESS": (409, "model_install_in_progress"),
}

# The engine's precisions as the names the API and the trade table use.
_PRECISIONS: dict[int, Precision] = {
    pb.MODEL_PRECISION_FP32: "fp32",
    pb.MODEL_PRECISION_FP16: "fp16",
    pb.MODEL_PRECISION_INT8: "int8",
}
_PRECISION_ENUMS: dict[Precision, pb.ModelPrecision] = {
    "fp32": pb.MODEL_PRECISION_FP32,
    "fp16": pb.MODEL_PRECISION_FP16,
    "int8": pb.MODEL_PRECISION_INT8,
}


def precision_options(
    model: LocalAsrModel, status: pb.ModelSetStatus | None
) -> list[PrecisionOption]:
    """The precisions the engine lists for ``model``'s set, each with its disclosure.

    The first one the engine lists is the default; every other carries its measured trade from
    :mod:`app.services.local_models.local_asr_precision`, or none when it was not measured.
    """
    if status is None:
        return []
    names = [_PRECISIONS[p] for p in status.precisions if p in _PRECISIONS]
    options = []
    for index, name in enumerate(names):
        measured = None if index == 0 else local_asr_precision.trade(model.id, name)
        options.append(
            PrecisionOption(
                precision=name,
                is_default=index == 0,
                trade=PrecisionTradeOut(**vars(measured)) if measured else None,
            )
        )
    return options


def chosen_precision(status: pb.ModelSetStatus | None) -> Precision | None:
    """The precision the engine serves (or will serve) the set at; ``None`` without a choice."""
    if status is None:
        return None
    return _PRECISIONS.get(status.precision)


def set_precision(model: LocalAsrModel, precision: Precision) -> LocalModelInstallState:
    """Ask the engine to serve ``model`` at ``precision``.

    Raises:
        engine_install.InstallRefusedError: The engine refused it, or could not be asked (503 ``engine_unavailable``).
    """
    try:
        reply = engine_install.engine_client.models_client().set_model_precision(
            engine_install.set_name(model), _PRECISION_ENUMS[precision]
        )
    except EngineError as exc:
        refusal = _PRECISION_REFUSALS.get(exc.reason)
        if refusal is None:
            logger.warning("The engine did not change a precision: %s", type(exc).__name__)
            raise engine_install.InstallRefusedError(503, "engine_unavailable") from None
        raise engine_install.InstallRefusedError(*refusal) from None
    engine_install.refresh_served()
    return engine_install.install_state(model.id, reply.job)
