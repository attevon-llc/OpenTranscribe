"""The precision choice of a native Whisper model, without a database or an engine.

``app.services.local_models.local_asr_precision`` is the one table of measured trades; ``model_precision`` turns the
engine's ``ModelSetStatus.precisions`` into the options the library lists, each with its
disclosure, and asks the engine for a choice (``SetModelPrecision``), mapping its refusals to the
codes the SPA translates.
"""

from __future__ import annotations

import pytest

from app.core import local_asr_catalog as catalog
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.errors import EnginePreconditionError
from app.engine_client.errors import EngineUnavailableError
from app.services.local_models import engine_install
from app.services.local_models import local_asr_precision
from app.services.local_models import model_precision


def _model(model_id: str) -> catalog.LocalAsrModel:
    entry = catalog.get(model_id)
    assert entry is not None
    return entry


def test_turbos_int8_trade_is_the_measured_ami_dev_row():
    trade = local_asr_precision.trade("large-v3-turbo", "int8")
    assert trade is not None
    assert trade.wer_delta_pp == pytest.approx(0.18)
    assert trade.worst_file_wer_delta_pp == pytest.approx(0.64)
    assert trade.speed_change_pct == pytest.approx(12.0)
    assert trade.vram_change_mib == -450
    assert trade.measured_on == "2026-12-08"
    assert "94,430" in trade.dataset


def test_an_unmeasured_variant_has_no_trade_and_every_row_names_a_catalog_model():
    assert local_asr_precision.trade("small", "int8") is None
    assert local_asr_precision.trade("large-v3-turbo", "fp16") is None
    for model_id, precision in local_asr_precision.MEASURED:
        assert catalog.get(model_id) is not None, model_id
        assert precision in ("int8", "fp32"), "a trade is measured against the default"


def test_the_engines_precisions_become_options_with_their_disclosure():
    status = pb.ModelSetStatus(
        name="whisper-large-v3-turbo-native",
        precisions=[pb.MODEL_PRECISION_FP16, pb.MODEL_PRECISION_INT8],
        precision=pb.MODEL_PRECISION_INT8,
        precision_pending=True,
    )
    options = model_precision.precision_options(_model("large-v3-turbo"), status)
    assert [(o.precision, o.is_default) for o in options] == [("fp16", True), ("int8", False)]
    assert options[0].trade is None
    assert options[1].trade is not None and options[1].trade.vram_change_mib == -450
    assert model_precision.chosen_precision(status) == "int8"
    small = model_precision.precision_options(_model("small"), status)
    assert small[1].trade is None
    assert model_precision.precision_options(_model("small"), None) == []
    assert model_precision.chosen_precision(None) is None


def test_an_export_reads_as_a_percent_of_its_steps():
    job = pb.ModelInstallJob(phase=pb.MODEL_INSTALL_PHASE_EXPORTING, step_done=30, step_total=120)
    state = engine_install.install_state("small", job)
    assert (state.status, state.percent) == ("exporting", 25.0)
    converting = pb.ModelInstallJob(phase=pb.MODEL_INSTALL_PHASE_CONVERTING)
    assert engine_install.install_state("small", converting).percent is None


def test_a_choice_asks_the_engine_for_the_models_set_at_that_precision(model_engine):
    state = model_precision.set_precision(_model("large-v3-turbo"), "int8")
    assert model_engine.precisions == [("whisper-large-v3-turbo-native", pb.MODEL_PRECISION_INT8)]
    assert state.model_id == "large-v3-turbo" and state.status == "exporting"


@pytest.mark.parametrize(
    ("reason", "status_code", "code"),
    [
        ("INSTALL_IN_PROGRESS", 409, "model_install_in_progress"),
        ("MODEL_NOT_INSTALLED", 409, "local_model_not_installed"),
        ("PRECISION_UNSUPPORTED", 422, "precision_unsupported"),
        ("MODEL_NOT_OFFERED", 403, "model_not_offered_in_profile"),
    ],
)
def test_an_engine_refusal_of_a_choice_maps_to_a_status_and_code(
    model_engine, reason, status_code, code
):
    model_engine.precision_refusal = EnginePreconditionError(
        "x", status="FAILED_PRECONDITION", reason=reason
    )
    with pytest.raises(engine_install.InstallRefusedError) as refused:
        model_precision.set_precision(_model("large-v3-turbo"), "int8")
    assert (refused.value.status_code, refused.value.code) == (status_code, code)
    assert code in engine_install.ERROR_MESSAGES


def test_an_engine_that_cannot_be_asked_is_engine_unavailable(model_engine):
    model_engine.refuse = EngineUnavailableError("down", status="UNAVAILABLE")
    with pytest.raises(engine_install.InstallRefusedError) as refused:
        model_precision.set_precision(_model("large-v3-turbo"), "int8")
    assert (refused.value.status_code, refused.value.code) == (503, "engine_unavailable")
