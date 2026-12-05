"""``engine.pipeline_backend`` and ``engine.engine_families``: who serves a file, and the chain.

Four things are pinned: the default (``python``) is today's chain unchanged; an enabled family
goes ``engine_job`` (queue ``engine``) then ``engine_save`` (cpu); a family that is not enabled,
a deployment with no engine, a CPU model and a cloud provider all stay on their own links; and
an explicit Parakeet model while Parakeet is off is refused with 409 rather than run on Whisper.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from app.core.celery import celery_app
from app.core.queues import CeleryQueues
from app.services import engine_switch
from app.tasks.transcription import dispatch
from app.tasks.transcription.engine_routing import ASR_FAMILY_UNAVAILABLE
from app.tasks.transcription.engine_routing import EngineRoute
from app.tasks.transcription.engine_routing import resolve_engine_route
from app.tasks.transcription.hooks import DispatchBlockedError
from tests.unit._plan_contexts import make_plan

pytestmark = pytest.mark.unit

_DB: Any = None  # the settings are read through the patched ``get_settings_map``

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def settings_map(monkeypatch):
    """The two ``engine.*`` settings, with an engine mounted in the deployment."""
    values: dict[str, str] = {}
    monkeypatch.setenv("OT_ENGINE_INTERNAL_SECRET_FILE", "/run/secrets/ot_engine_internal_secret")
    monkeypatch.setattr(engine_switch, "get_settings_map", lambda db, keys: dict(values))
    return values


def _names(stages) -> list[str]:
    return [s.task for s in stages]


def test_the_default_backend_is_python_and_the_chain_is_unchanged(settings_map):
    plan = make_plan("local_gpu")
    assert resolve_engine_route(_DB, plan, whisper_model=None) is None
    stages = dispatch._transcribe_stages(plan, None, 2, 3)
    assert _names(stages) == ["transcription.gpu_transcribe"]
    assert stages[0].options["queue"] == plan.transcription.queue


def test_an_enabled_family_runs_engine_job_on_the_engine_queue_then_saves_on_cpu(settings_map):
    settings_map.update(
        {"engine.pipeline_backend": "engine", "engine.engine_families": "whisper,external"}
    )
    plan = make_plan("local_gpu")
    route = resolve_engine_route(_DB, plan, whisper_model=None)
    assert route == EngineRoute(family="whisper", explicit_model=False)
    stages = dispatch._transcribe_stages(plan, route, 2, 3)
    assert _names(stages) == ["transcription.engine_job", "transcription.engine_save"]
    assert [s.options["queue"] for s in stages] == [CeleryQueues.ENGINE, CeleryQueues.CPU]
    assert all(s.options["priority"] == 2 for s in stages)


def test_a_model_the_user_named_is_marked_explicit(settings_map):
    settings_map.update({"engine.pipeline_backend": "engine", "engine.engine_families": "whisper"})
    route = resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model="large-v3")
    assert route is not None and route.explicit_model is True


@pytest.mark.parametrize(
    "values",
    [
        {"engine.pipeline_backend": "engine"},  # no family listed
        {"engine.pipeline_backend": "engine", "engine.engine_families": "parakeet"},
        {"engine.pipeline_backend": "python", "engine.engine_families": "whisper"},
        {"engine.pipeline_backend": "engine", "engine.engine_families": "nonsense"},
    ],
)
def test_a_family_that_is_not_enabled_runs_on_python(settings_map, values):
    settings_map.update(values)
    assert resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=None) is None


def test_a_deployment_without_an_engine_never_routes_to_it(settings_map, monkeypatch):
    settings_map.update({"engine.pipeline_backend": "engine", "engine.engine_families": "whisper"})
    monkeypatch.delenv("OT_ENGINE_INTERNAL_SECRET_FILE")
    assert resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=None) is None


@pytest.mark.parametrize("transcription", ["local_cpu", "cloud_speakers", "cloud_text_word"])
def test_cpu_models_and_cloud_providers_keep_their_own_links(settings_map, transcription):
    settings_map.update(
        {"engine.pipeline_backend": "engine", "engine.engine_families": "whisper,parakeet,external"}
    )
    assert resolve_engine_route(_DB, make_plan(transcription), whisper_model=None) is None


def test_an_explicit_parakeet_model_is_refused_with_409_when_parakeet_is_not_enabled(settings_map):
    settings_map.update({"engine.pipeline_backend": "engine", "engine.engine_families": "whisper"})
    with pytest.raises(DispatchBlockedError) as err:
        resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model="parakeet-tdt-0_6b-v3")
    assert err.value.status_code == 409
    assert isinstance(err.value.detail, dict)
    assert err.value.detail["code"] == ASR_FAMILY_UNAVAILABLE


def test_a_parakeet_model_is_refused_on_the_python_backend_too(settings_map):
    with pytest.raises(DispatchBlockedError) as err:
        resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model="parakeet-tdt-0_6b-v3")
    assert err.value.status_code == 409


def test_parakeet_routes_to_the_engine_once_enabled(settings_map):
    settings_map.update(
        {"engine.pipeline_backend": "engine", "engine.engine_families": "parakeet,whisper"}
    )
    route = resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model="parakeet-tdt-0_6b-v3")
    assert route == EngineRoute(family="parakeet", explicit_model=True)


def test_the_route_survives_the_stage_context():
    route = EngineRoute(family="whisper", explicit_model=True)
    assert EngineRoute.from_context(route.to_context()) == route
    assert EngineRoute.from_context(None) is None


def test_the_engine_tasks_are_registered_and_routed():
    celery_app.loader.import_default_modules()
    routes: dict[str, Any] = celery_app.conf.task_routes
    assert routes["transcription.engine_job"] == {"queue": CeleryQueues.ENGINE}
    assert routes["transcription.engine_save"] == {"queue": CeleryQueues.CPU}
    assert "transcription.engine_job" in celery_app.tasks
    assert CeleryQueues.ENGINE in CeleryQueues.ALL


def test_the_cloud_asr_worker_consumes_the_engine_queue_in_every_deployment_shape():
    base = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    command = base["services"]["celery-cloud-asr-worker"]["command"]
    assert "-Q cloud-asr,engine " in command


def test_the_engine_overlay_gives_that_worker_the_engine_address_and_secret():
    overlay = yaml.safe_load((ROOT / "docker-compose.engine.yml").read_text(encoding="utf-8"))
    service = overlay["services"]["celery-cloud-asr-worker"]
    assert "DIAR_NATIVE_URL=http://ot-engine:8710" in service["environment"]
    assert "ot_engine_internal_secret" in service["secrets"]
