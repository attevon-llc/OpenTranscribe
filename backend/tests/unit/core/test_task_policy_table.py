"""Every registered task names a policy; a per-task option exists only as a recorded exception.

The exception list only shrinks (JOB-2). The expected value of an option is the policy's own, or
the app default where the policy leaves it unset.
"""

from __future__ import annotations

import pytest
from celery import Task

from app.core.celery import celery_app
from app.core.task_policy import POLICIES
from app.core.task_policy import POLICY_ATTRIBUTES
from app.core.task_policy import TASK_POLICY_EXCEPTIONS

#: Ratchet: lower this when an exception is removed; never raise it.
MAX_POLICY_EXCEPTIONS = 33


_CONFIG_NAMES = dict(Task.from_config)


def _registered() -> dict[str, Task]:
    celery_app.loader.import_default_modules()
    return {
        name: task
        for name, task in celery_app.tasks.items()
        if not name.startswith("celery.") and task.__module__.startswith("app.")
    }


def _overrides(task: Task) -> set[str]:
    """Policy options whose value on this task is not what its policy gives.

    The expected value is the policy class's own, or the app default where the policy leaves the
    option unset (``bind`` copies app configuration into any option that is ``None``).
    """
    policy = POLICIES[task.policy]
    changed = set()
    for attr in POLICY_ATTRIBUTES:
        expected = getattr(policy, attr, None)
        if expected is None and attr in _CONFIG_NAMES:
            expected = celery_app.conf[_CONFIG_NAMES[attr]]
        elif expected is None:
            expected = getattr(Task, attr, None)
        if getattr(task, attr, None) != expected:
            changed.add(attr)
    return changed


def test_every_registered_task_names_a_policy() -> None:
    unnamed = sorted(
        name
        for name, task in _registered().items()
        if getattr(task, "policy", None) not in POLICIES
    )
    assert unnamed == []


def test_a_task_sets_a_policy_option_only_when_it_is_a_recorded_exception() -> None:
    drift: dict[str, tuple[set[str], set[str]]] = {}
    for name, task in _registered().items():
        recorded = (
            TASK_POLICY_EXCEPTIONS[name].attributes if name in TASK_POLICY_EXCEPTIONS else set()
        )
        if _overrides(task) != set(recorded):
            drift[name] = (_overrides(task), set(recorded))
    assert drift == {}


def test_every_exception_names_a_registered_task_and_gives_a_reason() -> None:
    registered = _registered()
    assert sorted(set(TASK_POLICY_EXCEPTIONS) - set(registered)) == []
    assert [n for n, e in TASK_POLICY_EXCEPTIONS.items() if not e.reason.strip()] == []


def test_the_exception_list_only_shrinks() -> None:
    assert len(TASK_POLICY_EXCEPTIONS) <= MAX_POLICY_EXCEPTIONS


@pytest.mark.parametrize("name", ["transcription.postprocess", "system.recover_user_files"])
def test_a_task_classed_not_idempotent_in_the_inventory_is_durable_only_with_its_guard(
    name: str,
) -> None:
    """Both were made safe to run twice on phase 0 (tests/unit/transcription/test_postprocess.py,
    tests/unit/jobs/test_task_recovery_service.py); late acknowledgement is allowed, not assumed."""
    celery_app.loader.import_default_modules()
    assert celery_app.tasks[name].policy == "durable"
