"""``/api/admin/local-models``: the weight precision of an installed native Whisper model.

INT8 Whisper is an opt-in per model; FP16 stays the default. The catalog lists every precision the
engine says it can serve for a model, each with its disclosure: the measured accuracy, speed and
memory trade against the default (``app.core.local_asr_precision``), or none when it was not
measured. Choosing one asks the engine (``SetModelPrecision``); the engine's job is reported like an
install, with the export's progress.
"""

from __future__ import annotations

import pytest

from app.api.endpoints import local_models
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.errors import EnginePreconditionError
from app.engine_client.errors import EngineUnavailableError

URL = "/api/admin/local-models"
PRECISION = f"{URL}/precision"
TURBO = "whisper-large-v3-turbo-native"
SMALL = "whisper-small-native"

pytestmark = pytest.mark.usefixtures("pipeline_env")

CUDA_INT8 = [pb.MODEL_PRECISION_FP16, pb.MODEL_PRECISION_INT8]


@pytest.fixture
def audit_events(monkeypatch):
    captured: list[dict] = []
    monkeypatch.setattr(local_models.audit_logger, "log", lambda **kw: captured.append(kw))
    return captured


@pytest.fixture(autouse=True)
def _active_model_and_no_live_engine(monkeypatch):
    monkeypatch.setattr(local_models, "_active_model", lambda: "base")
    from app.services.live import engine_pick
    from app.services.live.engine_pick import LiveCapacity

    no_streaming = LiveCapacity("e", 2, ("parakeet", "whisper"))
    monkeypatch.setattr(engine_pick, "read_live_capacities", lambda: (no_streaming,))


def _installed(name: str, precisions=CUDA_INT8, precision=pb.MODEL_PRECISION_FP16, **extra):
    return pb.ModelSetStatus(
        name=name,
        state=pb.MODEL_SET_STATE_INSTALLED,
        served=True,
        precisions=precisions,
        precision=precision,
        **extra,
    )


def _choose(client, headers, model_id="large-v3-turbo", precision="int8"):
    return client.post(
        PRECISION, json={"model_id": model_id, "precision": precision}, headers=headers
    )


class TestCatalogDisclosure:
    def test_each_precision_the_engine_serves_is_listed_with_its_measured_trade(
        self, client, super_admin_token_headers, model_engine
    ):
        model_engine.sets = [_installed(TURBO), _installed(SMALL)]

        rows = {
            m["id"]: m for m in client.get(URL, headers=super_admin_token_headers).json()["models"]
        }

        turbo = rows["large-v3-turbo"]
        assert turbo["precision"] == "fp16" and turbo["precision_pending"] is False
        options = {o["precision"]: o for o in turbo["precisions"]}
        assert list(options) == ["fp16", "int8"]
        assert options["fp16"]["is_default"] is True and options["fp16"]["trade"] is None
        trade = options["int8"]["trade"]
        assert options["int8"]["is_default"] is False
        assert trade["wer_delta_pp"] == pytest.approx(0.18)
        assert trade["worst_file_wer_delta_pp"] == pytest.approx(0.64)
        assert trade["speed_change_pct"] == pytest.approx(12.0)
        assert trade["vram_change_mib"] == -450
        assert "AMI" in trade["dataset"] and trade["measured_on"] == "2026-12-08"
        small_int8 = {o["precision"]: o for o in rows["small"]["precisions"]}["int8"]
        assert small_int8["trade"] is None, "an unmeasured variant carries no guessed number"

    def test_a_cpu_engine_lists_fp32_alone_and_a_set_with_no_choice_lists_nothing(
        self, client, super_admin_token_headers, model_engine
    ):
        model_engine.sets = [
            _installed(
                TURBO, precisions=[pb.MODEL_PRECISION_FP32], precision=pb.MODEL_PRECISION_FP32
            ),
            pb.ModelSetStatus(name="parakeet-tdt-0_6b-v3", state=pb.MODEL_SET_STATE_INSTALLED),
        ]

        rows = {
            m["id"]: m for m in client.get(URL, headers=super_admin_token_headers).json()["models"]
        }

        assert [o["precision"] for o in rows["large-v3-turbo"]["precisions"]] == ["fp32"]
        assert rows["large-v3-turbo"]["precision"] == "fp32"
        assert rows["parakeet-tdt-0.6b-v3"]["precisions"] == []
        assert rows["parakeet-tdt-0.6b-v3"]["precision"] is None

    def test_a_choice_waiting_for_the_next_start_is_reported(
        self, client, super_admin_token_headers, model_engine
    ):
        model_engine.sets = [
            _installed(TURBO, precision=pb.MODEL_PRECISION_INT8, precision_pending=True)
        ]
        turbo = client.get(URL, headers=super_admin_token_headers).json()["models"][0]
        assert (turbo["precision"], turbo["precision_pending"]) == ("int8", True)

    def test_an_export_reports_its_progress(self, client, super_admin_token_headers, model_engine):
        job = pb.ModelInstallJob(
            phase=pb.MODEL_INSTALL_PHASE_EXPORTING, step_done=100, step_total=400
        )
        model_engine.sets = [_installed(TURBO, job=job)]
        turbo = client.get(URL, headers=super_admin_token_headers).json()["models"][0]
        assert turbo["install"]["status"] == "exporting"
        assert turbo["install"]["percent"] == 25.0


class TestChoose:
    def test_asks_the_engine_for_the_models_set_at_the_precision_and_audits_it(
        self, client, super_admin_token_headers, model_engine, audit_events
    ):
        model_engine.sets = [_installed(TURBO)]

        r = _choose(client, super_admin_token_headers)

        assert r.status_code == 202, r.text
        assert r.json()["model_id"] == "large-v3-turbo" and r.json()["status"] == "exporting"
        assert model_engine.precisions == [(TURBO, pb.MODEL_PRECISION_INT8)]
        details = audit_events[-1]["details"]
        assert (details["action"], details["precision"]) == ("precision_set", "int8")

    def test_only_a_super_admin_may_choose(
        self, client, admin_token_headers, user_token_headers, model_engine
    ):
        model_engine.sets = [_installed(TURBO)]
        for headers in (admin_token_headers, user_token_headers):
            assert _choose(client, headers).status_code == 403
        assert model_engine.precisions == []

    def test_a_model_not_installed_is_a_409_and_asks_the_engine_nothing(
        self, client, super_admin_token_headers, model_engine
    ):
        model_engine.sets = [pb.ModelSetStatus(name=TURBO, state=pb.MODEL_SET_STATE_NOT_INSTALLED)]
        r = _choose(client, super_admin_token_headers)
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "local_model_not_installed"
        assert model_engine.precisions == []

    def test_a_precision_the_engine_does_not_list_is_a_422_and_asks_nothing(
        self, client, super_admin_token_headers, model_engine
    ):
        model_engine.sets = [_installed(TURBO, precisions=[pb.MODEL_PRECISION_FP16])]
        r = _choose(client, super_admin_token_headers)
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "precision_unsupported"
        assert model_engine.precisions == []

    @pytest.mark.parametrize("bad", [{"model_id": "nope", "precision": "int8"}])
    def test_a_model_outside_the_catalog_is_a_400(
        self, client, super_admin_token_headers, model_engine, bad
    ):
        r = client.post(PRECISION, json=bad, headers=super_admin_token_headers)
        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "unknown_local_model"

    def test_an_unknown_precision_name_is_refused_by_the_contract(
        self, client, super_admin_token_headers, model_engine
    ):
        r = _choose(client, super_admin_token_headers, precision="int4")
        assert r.status_code == 422
        assert model_engine.precisions == []

    @pytest.mark.parametrize(
        ("reason", "status", "code"),
        [
            ("INSTALL_IN_PROGRESS", 409, "model_install_in_progress"),
            ("MODEL_NOT_INSTALLED", 409, "local_model_not_installed"),
            ("PRECISION_UNSUPPORTED", 422, "precision_unsupported"),
            ("MODEL_NOT_OFFERED", 403, "model_not_offered_in_profile"),
        ],
    )
    def test_an_engine_refusal_reaches_the_admin_as_a_code(
        self, client, super_admin_token_headers, model_engine, reason, status, code
    ):
        model_engine.sets = [_installed(TURBO)]
        model_engine.precision_refusal = EnginePreconditionError(
            "refused /secret/path", status="FAILED_PRECONDITION", reason=reason
        )

        r = _choose(client, super_admin_token_headers)

        assert r.status_code == status
        assert r.json()["detail"]["code"] == code
        assert "secret" not in r.text, "the engine's message never reaches the wire"

    def test_an_engine_that_cannot_be_asked_is_a_503(
        self, client, super_admin_token_headers, model_engine
    ):
        model_engine.refuse = EngineUnavailableError("down", status="UNAVAILABLE")
        r = _choose(client, super_admin_token_headers)
        assert r.status_code == 503
        assert r.json()["detail"]["code"] == "engine_unavailable"
