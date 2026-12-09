"""``/api/admin/local-models``: list, install, cancel, uninstall, licence acceptance (#1246).

The engine's model-set admin calls are a recorder (``fixtures.engine_served.model_engine``): the
assertions are on what the engine was ASKED (the manifest set) and on what the API answered. The
engine downloads, checks and verifies a set itself; nothing here touches the network.
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from app.api.endpoints import local_models
from app.core import local_asr_catalog as catalog
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.errors import EnginePreconditionError
from app.engine_client.errors import EngineUnavailableError

URL = "/api/admin/local-models"
INSTALL = f"{URL}/install"
CANCEL = f"{URL}/install/cancel"
UNINSTALL = f"{URL}/uninstall"
CRISPER = "nyrahealth/faster_CrisperWhisper"

pytestmark = pytest.mark.usefixtures("pipeline_env")


def _entry(model_id: str) -> catalog.LocalAsrModel:
    entry = catalog.get(model_id)
    assert entry is not None
    return entry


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


def _post(client, headers, model_id="tiny.en", **extra):
    return client.post(INSTALL, json={"model_id": model_id, **extra}, headers=headers)


class TestWhoMayCall:
    @pytest.mark.parametrize(
        ("method", "path", "kwargs"),
        [
            ("get", URL, {}),
            ("post", INSTALL, {"json": {"model_id": "tiny.en"}}),
            ("post", CANCEL, {"json": {"model_id": "tiny.en"}}),
            ("post", UNINSTALL, {"json": {"model_id": "tiny.en"}}),
        ],
    )
    def test_a_plain_admin_and_a_user_are_refused(
        self, client, admin_token_headers, user_token_headers, model_engine, method, path, kwargs
    ):
        for headers in (admin_token_headers, user_token_headers):
            assert getattr(client, method)(path, headers=headers, **kwargs).status_code == 403
        assert model_engine.installs == [] and model_engine.cancels == []
        assert model_engine.uninstalls == []

    def test_lite_has_no_local_models(
        self, client, super_admin_token_headers, model_engine, pipeline_env
    ):
        pipeline_env("lite")
        r = _post(client, super_admin_token_headers)
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "local_asr_unavailable"
        assert model_engine.installs == []


class TestCatalog:
    def test_each_row_carries_the_engines_install_and_served_state(
        self, client, super_admin_token_headers, model_engine
    ):
        model_engine.sets = [
            pb.ModelSetStatus(
                name="whisper-base-native", state=pb.MODEL_SET_STATE_INSTALLED, served=True
            ),
            pb.ModelSetStatus(
                name="whisper-tiny.en-native",
                state=pb.MODEL_SET_STATE_NOT_INSTALLED,
                job=pb.ModelInstallJob(
                    phase=pb.MODEL_INSTALL_PHASE_PULLING, bytes_done=1, bytes_total=4
                ),
            ),
        ]

        body = client.get(URL, headers=super_admin_token_headers).json()

        rows = {m["id"]: m for m in body["models"]}
        assert (rows["base"]["installed"], rows["base"]["served"]) == (True, True)
        assert rows["tiny.en"]["install"]["status"] == "pulling"
        assert rows["tiny.en"]["install"]["percent"] == 25.0
        assert (body["engine_reachable"], body["installing"]) == (True, "tiny.en")
        assert "download" not in body and "free_bytes" not in body

    def test_an_engine_that_cannot_be_asked_does_not_break_the_list(
        self, client, super_admin_token_headers, model_engine
    ):
        model_engine.refuse = EngineUnavailableError("down", status="UNAVAILABLE")

        r = client.get(URL, headers=super_admin_token_headers)

        assert r.status_code == 200
        assert r.json()["engine_reachable"] is False
        assert not any(m["installed"] for m in r.json()["models"])


class TestInstall:
    def test_asks_the_engine_for_the_models_set_and_audits_it(
        self, client, super_admin_token_headers, model_engine, audit_events
    ):
        r = _post(client, super_admin_token_headers)

        assert r.status_code == 202, r.text
        assert r.json()["model_id"] == "tiny.en" and r.json()["status"] == "pulling"
        assert model_engine.installs == ["whisper-tiny.en-native"]
        assert audit_events[-1]["details"]["action"] == "install_started"

    def test_a_streaming_model_is_installed_as_its_set_once_its_licence_is_accepted(
        self, client, super_admin_token_headers, model_engine, monkeypatch
    ):
        from app.services.local_models import licence_acceptance

        monkeypatch.setattr(licence_acceptance, "is_accepted", lambda _db, _entry: True)
        r = _post(client, super_admin_token_headers, "nemotron-speech-streaming-en-0_6b")

        assert r.status_code == 202, r.text
        assert model_engine.installs == ["nemotron-speech-streaming-en-0_6b"]

    def test_refuses_anything_outside_the_catalog(
        self, client, super_admin_token_headers, model_engine
    ):
        r = _post(client, super_admin_token_headers, "someone/else")
        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "unknown_local_model"
        assert model_engine.installs == []

    def test_an_installed_model_is_refused(self, client, super_admin_token_headers, model_engine):
        model_engine.sets = [
            pb.ModelSetStatus(name="whisper-tiny.en-native", state=pb.MODEL_SET_STATE_INSTALLED)
        ]
        r = _post(client, super_admin_token_headers)
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "local_model_already_installed"
        assert model_engine.installs == []

    @pytest.mark.parametrize(
        ("reason", "status", "code"),
        [
            ("INSTALL_IN_PROGRESS", 409, "model_install_in_progress"),
            ("LICENCE_NOT_ACCEPTED", 409, "licence_not_accepted"),
            ("MODEL_NOT_OFFERED", 403, "model_not_offered_in_profile"),
        ],
    )
    def test_an_engine_refusal_reaches_the_admin_as_a_code(
        self, client, super_admin_token_headers, model_engine, reason, status, code
    ):
        model_engine.sets = []
        refusal = EnginePreconditionError("refused", status="FAILED_PRECONDITION", reason=reason)
        model_engine.install_refusal = refusal

        r = _post(client, super_admin_token_headers)

        assert r.status_code == status
        assert r.json()["detail"]["code"] == code
        assert "refused" not in r.text, "the engine's message never reaches the wire"

    def test_an_engine_that_cannot_be_asked_is_a_503(
        self, client, super_admin_token_headers, model_engine
    ):
        model_engine.refuse = EngineUnavailableError("down", status="UNAVAILABLE")
        r = _post(client, super_admin_token_headers)
        assert r.status_code == 503
        assert r.json()["detail"]["code"] == "engine_unavailable"


class TestCancel:
    def test_with_nothing_installing_it_is_a_404(
        self, client, super_admin_token_headers, model_engine
    ):
        r = client.post(CANCEL, json={"model_id": "tiny.en"}, headers=super_admin_token_headers)
        assert r.status_code == 404
        assert r.json()["detail"]["code"] == "no_model_install"

    def test_a_running_install_is_asked_to_stop(
        self, client, super_admin_token_headers, model_engine, audit_events
    ):
        model_engine.installing.add("whisper-tiny.en-native")
        r = client.post(CANCEL, json={"model_id": "tiny.en"}, headers=super_admin_token_headers)
        assert r.status_code == 200
        assert r.json() == {"model_id": "tiny.en", "cancelled": True}
        assert model_engine.cancels == ["whisper-tiny.en-native"]
        assert audit_events[-1]["details"]["action"] == "install_cancelled"


class TestUninstall:
    def _uninstall(self, client, headers, model_id="tiny.en"):
        return client.post(UNINSTALL, json={"model_id": model_id}, headers=headers)

    def test_asks_the_engine_to_remove_the_models_set_and_audits_it(
        self, client, super_admin_token_headers, model_engine, audit_events
    ):
        r = self._uninstall(client, super_admin_token_headers)
        assert r.status_code == 200
        assert r.json() == {"model_id": "tiny.en", "removed": True}
        assert model_engine.uninstalls == ["whisper-tiny.en-native"]
        assert audit_events[-1]["details"]["action"] == "uninstalled"

    @pytest.mark.parametrize(
        ("model_id", "code"),
        [("base", "local_model_active"), ("large-v3-turbo", "local_model_required")],
    )
    def test_the_active_and_the_default_model_are_refused_before_the_engine_is_asked(
        self, client, super_admin_token_headers, model_engine, model_id, code
    ):
        assert _entry("large-v3-turbo").is_default
        r = self._uninstall(client, super_admin_token_headers, model_id)
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == code
        assert model_engine.uninstalls == []

    def test_refuses_anything_outside_the_catalog(
        self, client, super_admin_token_headers, model_engine
    ):
        r = self._uninstall(client, super_admin_token_headers, "../../etc")
        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "unknown_local_model"
        assert model_engine.uninstalls == []

    @pytest.mark.parametrize(
        ("reason", "code"),
        [
            ("MODEL_IN_USE", "local_model_in_use"),
            ("MODEL_REQUIRED", "local_model_required"),
            ("INSTALL_IN_PROGRESS", "model_install_in_progress"),
            ("MODEL_STORE_NOT_WRITABLE", "local_model_store_read_only"),
        ],
    )
    def test_an_engine_refusal_reaches_the_admin_as_a_code(
        self, client, super_admin_token_headers, model_engine, reason, code
    ):
        model_engine.uninstall_refusal = EnginePreconditionError(
            "refused /models/x", status="FAILED_PRECONDITION", reason=reason
        )
        r = self._uninstall(client, super_admin_token_headers)
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == code
        assert "/models/x" not in r.text, "the engine's message never reaches the wire"

    def test_an_engine_that_cannot_be_asked_is_a_503(
        self, client, super_admin_token_headers, model_engine
    ):
        model_engine.refuse = EngineUnavailableError("down", status="UNAVAILABLE")
        r = self._uninstall(client, super_admin_token_headers)
        assert r.status_code == 503
        assert r.json()["detail"]["code"] == "engine_unavailable"


class TestLicenceAcceptance:
    """A model whose licence needs acceptance (D15) is listed unaccepted and not installable,
    and becomes installable once an administrator accepts the version they were shown."""

    VERSION = "9" * 64
    ACCEPT = f"{URL}/licence-acceptances"

    @pytest.fixture
    def gated(self, monkeypatch, tmp_path):
        from app.services.local_models import licence_acceptance

        entry = dataclasses.replace(
            _entry("tiny.en"), acceptance_required=True, licence_sha256=self.VERSION
        )
        monkeypatch.setattr(
            catalog,
            "LOCAL_ASR_MODELS",
            tuple(entry if m.id == "tiny.en" else m for m in catalog.LOCAL_ASR_MODELS),
        )
        monkeypatch.setattr(catalog, "get", lambda mid: entry if mid == "tiny.en" else None)
        monkeypatch.setattr(licence_acceptance, "MODEL_LICENCES_DIR", str(tmp_path))
        return entry

    def test_unaccepted_it_is_listed_so_and_refused_before_the_engine_is_asked(
        self, client, super_admin_token_headers, model_engine, gated
    ):
        listed = client.get(URL, headers=super_admin_token_headers).json()["models"]
        row = next(m for m in listed if m["id"] == "tiny.en")
        assert (row["licence_acceptance_required"], row["licence_accepted"]) == (True, False)

        r = _post(client, super_admin_token_headers)

        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "licence_not_accepted"
        assert model_engine.installs == []

    def test_accepting_the_shown_version_lets_the_install_start(
        self, client, super_admin_token_headers, model_engine, gated, audit_events
    ):
        r = client.post(
            self.ACCEPT,
            json={"model_id": "tiny.en", "licence_version": self.VERSION},
            headers=super_admin_token_headers,
        )

        assert r.status_code == 201
        assert _post(client, super_admin_token_headers).status_code == 202
        assert model_engine.installs == ["whisper-tiny.en-native"]

    def test_a_version_that_is_no_longer_current_is_refused(
        self, client, super_admin_token_headers, model_engine, gated
    ):
        r = client.post(
            self.ACCEPT,
            json={"model_id": "tiny.en", "licence_version": "8" * 64},
            headers=super_admin_token_headers,
        )
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "licence_version_changed"


class TestStreamingModelLicences:
    """Accepting a streaming model's licence writes the record the engine reads, naming the set."""

    EN = "nemotron-speech-streaming-en-0_6b"
    ACCEPT = f"{URL}/licence-acceptances"

    def test_accepting_it_records_the_set_and_the_row_reports_the_engine_install(
        self, client, super_admin_token_headers, model_engine, monkeypatch, tmp_path
    ):
        from app.core import live_streaming_catalog
        from app.services.local_models import licence_acceptance

        monkeypatch.setattr(licence_acceptance, "MODEL_LICENCES_DIR", str(tmp_path))
        model = live_streaming_catalog.get(self.EN)
        assert model is not None
        model_engine.sets = [pb.ModelSetStatus(name=self.EN, state=pb.MODEL_SET_STATE_INSTALLED)]

        r = client.post(
            self.ACCEPT,
            json={"model_id": self.EN, "licence_version": model.licence_sha256},
            headers=super_admin_token_headers,
        )

        assert r.status_code == 201
        log = tmp_path / licence_acceptance.LOG_FILE
        line = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
        assert (line["model_id"], line["method"]) == (self.EN, "admin_ui")
        body = client.get(URL, headers=super_admin_token_headers).json()
        row = next(m for m in body["streaming_models"] if m["id"] == self.EN)
        assert (row["licence_accepted"], row["installed"]) == (True, True)


class TestCatalogProfile:
    """The deployment profile decides which models exist for the library (D4)."""

    @pytest.fixture
    def hosted(self, monkeypatch):
        from app.services.local_models import catalog_profile

        monkeypatch.setattr(catalog_profile, "catalog_profile", lambda _db=None: "hosted")

    def test_the_hosted_list_leaves_out_a_non_commercial_model(
        self, client, super_admin_token_headers, model_engine, hosted
    ):
        body = client.get(URL, headers=super_admin_token_headers).json()

        assert body["profile"] == "hosted"
        assert CRISPER not in {m["id"] for m in body["models"]}

    def test_the_self_hosted_list_shows_it_as_restricted(
        self, client, super_admin_token_headers, model_engine
    ):
        body = client.get(URL, headers=super_admin_token_headers).json()
        crisper = next(m for m in body["models"] if m["id"] == CRISPER)

        assert body["profile"] == "self_hosted"
        assert (crisper["restricted"], crisper["commercial_use"]) == (True, False)

    def test_a_hosted_install_of_it_is_a_403_and_asks_the_engine_nothing(
        self, client, super_admin_token_headers, model_engine, hosted
    ):
        r = _post(
            client, super_admin_token_headers, CRISPER, acknowledged_licence_id="CC-BY-NC-4.0"
        )
        assert r.status_code == 403
        assert r.json()["detail"]["code"] == "model_not_offered_in_profile"
        assert model_engine.installs == []

    def test_a_hosted_activation_of_it_is_a_403(
        self, client, super_admin_token_headers, model_engine, hosted
    ):
        r = client.post(
            "/api/asr-settings/local-model/set",
            json={"model_name": CRISPER},
            headers=super_admin_token_headers,
        )
        assert r.status_code == 403
        assert r.json()["detail"]["code"] == "model_not_offered_in_profile"


class TestRestrictedInstall:
    """CrisperWhisper (non-commercial, licence pinned by the manifest) installs only after its
    licence is accepted and its licence id is echoed back (D4, D15), as its own engine set."""

    @pytest.fixture
    def accepted(self, monkeypatch):
        from app.services.local_models import licence_acceptance

        monkeypatch.setattr(licence_acceptance, "is_accepted", lambda _db, _entry: True)

    def test_its_licence_must_be_accepted_first(
        self, client, super_admin_token_headers, model_engine
    ):
        r = _post(
            client, super_admin_token_headers, CRISPER, acknowledged_licence_id="CC-BY-NC-4.0"
        )
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "licence_not_accepted"
        assert model_engine.installs == []

    @pytest.mark.usefixtures("accepted")
    def test_without_the_acknowledgement_nothing_starts(
        self, client, super_admin_token_headers, model_engine
    ):
        r = _post(client, super_admin_token_headers, CRISPER)
        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "licence_not_acknowledged"
        assert model_engine.installs == []

    @pytest.mark.usefixtures("accepted")
    def test_the_matching_licence_id_installs_its_native_set_and_is_audited(
        self, client, super_admin_token_headers, model_engine, audit_events
    ):
        r = _post(
            client, super_admin_token_headers, CRISPER, acknowledged_licence_id="CC-BY-NC-4.0"
        )
        assert r.status_code == 202
        assert model_engine.installs == ["whisper-crisperwhisper-native"]
        assert audit_events[-1]["details"]["licence_acknowledged"] == "CC-BY-NC-4.0"
