"""``engine.engine_families``: who serves a local GPU file, and the chain.

The engine is the only local GPU runtime. Four things are pinned: by default every family is
enabled and a local GPU file goes ``engine_job`` (queue ``engine``) then ``engine_save`` (cpu);
a family that is not enabled, or a deployment with no engine, is refused with 409
``asr_family_unavailable`` rather than run elsewhere (never ``None`` for a local GPU run); a cloud
provider keeps its own link and a lightweight CPU model takes the engine route like any other; and an explicit Parakeet model while Parakeet
is off is refused rather than run on Whisper.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from app.core import local_asr_catalog
from app.core.celery import celery_app
from app.core.queues import CeleryQueues
from app.services.engine_roles import engine_switch
from app.tasks.transcription import dispatch
from app.tasks.transcription import engine_routing
from app.tasks.transcription.engine_routing import ASR_FAMILY_UNAVAILABLE
from app.tasks.transcription.engine_routing import EngineRoute
from app.tasks.transcription.engine_routing import resolve_engine_route as _resolve
from app.tasks.transcription.engine_task import asr_models
from app.tasks.transcription.engine_task import engine_model_id
from app.tasks.transcription.hooks import DispatchBlockedError
from tests.unit.support._plan_contexts import make_plan

pytestmark = pytest.mark.unit

_DB: Any = None  # the settings are read through the patched ``get_settings_map``

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture
def settings_map(monkeypatch):
    """The two ``engine.*`` settings, with an engine mounted in the deployment."""
    values: dict[str, str] = {}
    monkeypatch.setenv("OT_ENGINE_INTERNAL_SECRET_FILE", "/run/secrets/ot_engine_internal_secret")
    monkeypatch.setattr(engine_switch, "get_settings_map", lambda db, keys: dict(values))
    return values


@pytest.fixture(autouse=True)
def user_family(monkeypatch):
    """The user's ``asr_family`` (``auto`` unless a test sets it), as ``_get_user_transcription_settings`` returns it."""
    chosen = {"asr_family": "auto"}
    monkeypatch.setattr(
        engine_routing, "_get_user_transcription_settings", lambda db, user_id: dict(chosen)
    )
    return chosen


def resolve_engine_route(db, plan, *, whisper_model, user_id=1):
    return _resolve(db, plan, whisper_model=whisper_model, user_id=user_id)


def _names(stages) -> list[str]:
    return [s.task for s in stages]


def test_by_default_every_family_is_enabled_and_the_chain_is_the_engines(settings_map):
    plan = make_plan("local_gpu")
    route = resolve_engine_route(_DB, plan, whisper_model=None)
    assert route == EngineRoute(family="auto", explicit_model=False)
    stages = dispatch._transcribe_stages(plan, route, 2, 3)
    assert _names(stages) == ["transcription.engine_job", "transcription.engine_save"]
    assert [s.options["queue"] for s in stages] == [CeleryQueues.ENGINE, CeleryQueues.CPU]
    assert all(s.options["priority"] == 2 for s in stages)


def test_a_listed_family_routes_to_the_engine(settings_map):
    settings_map.update({"engine.engine_families": "whisper,external"})
    route = resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=None)
    assert route == EngineRoute(family="whisper", explicit_model=False)


def test_a_lightweight_model_takes_the_engine_route_like_any_local_model(settings_map):
    plan = make_plan("fast_model")
    assert plan.transcription.queue == CeleryQueues.ENGINE
    route = resolve_engine_route(_DB, plan, whisper_model="tiny")
    assert route == EngineRoute(family="whisper", explicit_model=True)
    stages = dispatch._transcribe_stages(plan, route, 2, 3)
    assert _names(stages) == ["transcription.engine_job", "transcription.engine_save"]


def test_a_cloud_provider_keeps_its_own_link(settings_map):
    cloud_plan = make_plan("cloud_speakers")
    cloud = dispatch._transcribe_stages(cloud_plan, None, 2, 3)
    assert _names(cloud) == ["transcription.gpu_transcribe"]
    assert cloud[0].options["queue"] == cloud_plan.transcription.queue


def test_a_model_the_user_named_is_marked_explicit(settings_map):
    settings_map.update({"engine.engine_families": "whisper"})
    route = resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model="large-v3")
    assert route is not None and route.explicit_model is True


@pytest.mark.parametrize(
    "values",
    [
        {"engine.engine_families": ""},  # nothing listed
        {"engine.engine_families": "parakeet"},  # the user's family (whisper) is not listed
        {"engine.engine_families": "nonsense"},  # an unknown name is dropped, never trusted
    ],
)
def test_a_family_that_is_not_enabled_is_refused_not_run_elsewhere(settings_map, values):
    settings_map.update(values)
    with pytest.raises(DispatchBlockedError) as err:
        resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=None)
    assert err.value.status_code == 409
    detail = err.value.detail
    assert isinstance(detail, dict)
    assert detail["code"] == ASR_FAMILY_UNAVAILABLE
    assert detail["family"] == "whisper"


def test_a_deployment_without_an_engine_is_refused_not_run_elsewhere(settings_map, monkeypatch):
    monkeypatch.delenv("OT_ENGINE_INTERNAL_SECRET_FILE")
    with pytest.raises(DispatchBlockedError) as err:
        resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=None)
    assert err.value.status_code == 409
    detail = err.value.detail
    assert isinstance(detail, dict)
    assert detail["code"] == ASR_FAMILY_UNAVAILABLE


@pytest.mark.parametrize("transcription", ["cloud_speakers", "cloud_text_word"])
def test_cloud_providers_are_not_routed_to_the_engine(settings_map, transcription):
    settings_map.update({"engine.engine_families": "whisper,parakeet,external"})
    assert resolve_engine_route(_DB, make_plan(transcription), whisper_model=None) is None


def test_an_explicit_parakeet_model_is_refused_with_409_when_parakeet_is_not_enabled(settings_map):
    settings_map.update({"engine.engine_families": "whisper"})
    with pytest.raises(DispatchBlockedError) as err:
        resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model="parakeet-tdt-0_6b-v3")
    assert err.value.status_code == 409
    assert isinstance(err.value.detail, dict)
    assert err.value.detail["code"] == ASR_FAMILY_UNAVAILABLE


def test_a_parakeet_model_routes_under_the_default_families(settings_map):
    route = resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model="parakeet-tdt-0_6b-v3")
    assert route == EngineRoute(family="parakeet", explicit_model=True)


def test_parakeet_routes_to_the_engine_once_enabled(settings_map):
    settings_map.update({"engine.engine_families": "parakeet,whisper"})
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


def test_the_base_file_gives_that_worker_the_engine_address_and_secret():
    base = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    service = base["services"]["celery-cloud-asr-worker"]
    assert "OT_ENGINE_URL=http://ot-engine:8710" in service["environment"]
    assert "ot_engine_internal_secret" in service["secrets"]


def test_the_users_parakeet_family_routes_a_file_with_no_named_model_to_parakeet(
    settings_map, user_family
):
    settings_map.update({"engine.engine_families": "parakeet,whisper"})
    user_family["asr_family"] = "parakeet"
    route = resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=None)
    assert route == EngineRoute(family="parakeet", explicit_model=False)


def test_the_users_parakeet_family_is_refused_when_parakeet_is_not_enabled(
    settings_map, user_family
):
    settings_map.update({"engine.engine_families": "whisper"})
    user_family["asr_family"] = "parakeet"
    with pytest.raises(DispatchBlockedError) as err:
        resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=None)
    assert err.value.status_code == 409


def test_the_whisper_family_routes_to_whisper_even_when_parakeet_is_enabled(
    settings_map, user_family
):
    settings_map.update({"engine.engine_families": "parakeet,whisper"})
    user_family["asr_family"] = "whisper"
    route = resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=None)
    assert route == EngineRoute(family="whisper", explicit_model=False)


def test_auto_lets_the_engine_pick_the_family_per_file_once_parakeet_is_enabled(
    settings_map, user_family
):
    settings_map.update({"engine.engine_families": "parakeet,whisper"})
    user_family["asr_family"] = "auto"
    route = resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=None)
    assert route == EngineRoute(family="auto", explicit_model=False)


def test_a_model_named_for_the_file_wins_over_the_users_family(settings_map, user_family):
    settings_map.update({"engine.engine_families": "parakeet,whisper"})
    user_family["asr_family"] = "parakeet"
    route = resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model="large-v3")
    assert route == EngineRoute(family="whisper", explicit_model=True)


def test_the_family_of_a_named_model_is_its_catalog_family_not_its_spelling(
    settings_map, user_family
):
    """The catalog id is ``parakeet-tdt-0.6b-v3``; the old prefix test also passed that, but a
    catalog entry whose id does not start with its family would have been read as Whisper."""
    settings_map.update({"engine.engine_families": "parakeet,whisper"})
    parakeet = next(m for m in local_asr_catalog.LOCAL_ASR_MODELS if m.family == "parakeet")
    route = resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=parakeet.id)
    assert route == EngineRoute(family="parakeet", explicit_model=True)


def test_auto_is_whisper_while_parakeet_is_not_enabled(settings_map, user_family):
    settings_map.update({"engine.engine_families": "whisper"})
    user_family["asr_family"] = "auto"
    route = resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=None)
    assert route == EngineRoute(family="whisper", explicit_model=False)


def test_auto_with_only_parakeet_enabled_is_refused_for_lack_of_a_whisper_fallback(
    settings_map, user_family
):
    settings_map.update({"engine.engine_families": "parakeet"})
    user_family["asr_family"] = "auto"
    with pytest.raises(DispatchBlockedError) as err:
        resolve_engine_route(_DB, make_plan("local_gpu"), whisper_model=None)
    assert err.value.status_code == 409


def test_an_auto_job_names_no_model_so_the_engine_chooses_one():
    assert engine_model_id("auto", "large-v3-turbo") == ""
    assert engine_model_id("auto", "") == ""
    assert engine_model_id("parakeet", "parakeet-tdt-0.6b-v2") == "parakeet-tdt-0_6b-v2"
    assert engine_model_id("whisper", "large-v3-turbo") == "whisper-large-v3-turbo"


def test_both_parakeet_models_are_catalog_entries_the_engine_names_by_engine_id():
    v3 = local_asr_catalog.find("parakeet-tdt-0.6b-v3")
    v2 = local_asr_catalog.find("parakeet-tdt-0.6b-v2")
    assert v3 is not None and v2 is not None
    assert (v3.engine_id, v2.engine_id) == ("parakeet-tdt-0_6b-v3", "parakeet-tdt-0_6b-v2")


@pytest.mark.parametrize("model", local_asr_catalog.LOCAL_ASR_MODELS, ids=lambda m: m.id)
def test_the_engine_model_id_is_the_catalog_engine_id(model):
    assert engine_model_id(model.family, model.id) == model.engine_id


def test_crisperwhisper_goes_by_its_catalog_engine_id_not_a_whisper_prefix():
    assert engine_model_id("whisper", "crisperwhisper") == "whisper-crisperwhisper"


def test_a_whisper_model_under_a_parakeet_route_means_the_family_default():
    assert engine_model_id("parakeet", "large-v3-turbo") == ""


@pytest.mark.parametrize("family", ["auto", "parakeet"])
def test_a_routed_family_names_the_chosen_whisper_for_the_files_that_reach_whisper(family):
    """The deployment's Whisper size is the one a language-routed file runs (D-062): the engine's
    slot model ran instead while the request named none."""
    models = asr_models(EngineRoute(family=family), "small")
    assert (models.model, models.whisper_model) == ("", "whisper-small")
    assert models.allow_reroute, "Parakeet's language routing stays"


def test_the_whisper_family_runs_the_chosen_size_and_never_falls_back():
    """A chosen Whisper the engine does not serve fails the file; it never runs the slot's model."""
    models = asr_models(EngineRoute(family="whisper"), "small")
    assert (models.model, models.whisper_model) == ("whisper-small", "")
    assert models.allow_reroute is False


def test_a_model_named_for_the_file_is_sent_as_itself_with_no_whisper_leg():
    models = asr_models(EngineRoute(family="parakeet", explicit_model=True), "parakeet-tdt-0.6b-v3")
    assert (models.model, models.whisper_model, models.allow_reroute) == (
        "parakeet-tdt-0_6b-v3",
        "",
        False,
    )
