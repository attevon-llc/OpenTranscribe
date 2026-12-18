"""Each task has exactly one recommended model, and never a restricted one."""

from __future__ import annotations

import dataclasses

import pytest

from app.core import local_asr_catalog as catalog

IDS = [m.id for m in catalog.LOCAL_ASR_MODELS]


def test_the_tasks_are_the_documented_five():
    assert catalog.RECOMMENDED_TASKS == ("speed", "multilingual", "translation", "light_gpu", "cpu")


@pytest.mark.parametrize("task", catalog.RECOMMENDED_TASKS)
def test_each_task_has_exactly_one_recommendation(task):
    picks = [m.id for m in catalog.LOCAL_ASR_MODELS if task in m.recommended_for]
    assert len(picks) == 1, (task, picks)


@pytest.mark.parametrize("profile", catalog.PROFILES)
@pytest.mark.parametrize("task", catalog.RECOMMENDED_TASKS)
def test_every_profile_offers_each_served_pick(profile, task):
    """A pick on a model the engine does not serve is offered nowhere; a served one everywhere."""
    served = [
        m.id for m in catalog.LOCAL_ASR_MODELS if m.engine_served and task in m.recommended_for
    ]
    picks = [m.id for m in catalog.offered_models(profile) if task in m.recommended_for]
    assert picks == served, (profile, task, picks)


@pytest.mark.parametrize("model_id", IDS)
def test_no_restricted_model_is_recommended(model_id):
    m = catalog.get(model_id)
    assert m is not None
    assert (m.tier == "restricted") <= (m.recommended_for == ())


def test_a_translation_pick_can_translate():
    pick = next(m for m in catalog.LOCAL_ASR_MODELS if "translation" in m.recommended_for)
    assert pick.supports_translation is True


def test_the_provider_catalog_serves_the_recommendation():
    rows = {r["id"]: r for r in catalog.provider_model_dicts()}
    assert rows["parakeet-tdt-0.6b-v3"]["recommended_for"] == ["speed"]


def test_an_unknown_task_is_refused_at_construction():
    base = catalog.LOCAL_ASR_MODELS[0]
    with pytest.raises(ValueError, match="unknown recommended task"):
        dataclasses.replace(base, recommended_for=("fastest",))


def test_a_non_commercial_model_cannot_be_recommended():
    crisper = catalog.get("nyrahealth/faster_CrisperWhisper")
    assert crisper is not None
    with pytest.raises(ValueError, match="never a recommended pick"):
        dataclasses.replace(crisper, recommended_for=("speed",))
