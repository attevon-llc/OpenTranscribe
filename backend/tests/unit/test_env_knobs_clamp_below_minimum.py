"""Integer knobs that always treated a too-small value as the smallest allowed one.

``GPU_POISONED_MAX_REQUEUES=-1`` means no requeues, ``TRANSCRIPTION_INFRA_REQUEUE_ALERT_THRESHOLD=0``
means a threshold of one. Falling back to the default silently turned "none" into "two" and
"one" into "three".
"""

from __future__ import annotations

from typing import Any
from typing import cast

import pytest


@pytest.mark.parametrize("raw", ["0", "-3"])
def test_requeue_alert_threshold_below_one_is_one(monkeypatch, raw):
    from app.core import task_liveness
    from app.services.jobs.lease_metrics import update_transcription_lease_metrics

    class _Query:
        def filter(self, *args, **kwargs):
            return []

    class _Db:
        def query(self, *args):
            return _Query()

    seen: list[int] = []
    monkeypatch.setenv("TRANSCRIPTION_INFRA_REQUEUE_ALERT_THRESHOLD", raw)
    monkeypatch.setattr(task_liveness, "probe_runs", lambda ids: {})
    monkeypatch.setattr(
        task_liveness, "files_requeued_at_least", lambda threshold: seen.append(threshold)
    )

    update_transcription_lease_metrics(cast(Any, _Db()))

    assert seen == [1]
