"""The reprocess stage vocabulary has one definition (E-3 / U-17).

``speaker_clustering`` was handled by ``reprocess_dispatch`` (and by the downstream and enrich
stages) yet missing from the API's closed ``Literal``, so the branch was unreachable: a request
naming it was a 422. Three hand-kept lists drifted; these tests pin the one list instead.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.pipeline_stages import ReprocessStage
from app.schemas.processing_request import ReprocessRequest


def test_speaker_clustering_is_accepted_by_the_reprocess_api():
    request = ReprocessRequest(stages=["speaker_clustering"])

    assert request.stages == ["speaker_clustering"]


def test_an_unknown_stage_is_still_refused():
    with pytest.raises(ValidationError):
        ReprocessRequest(stages=["not_a_stage"])


@pytest.mark.parametrize("stage", list(ReprocessStage), ids=lambda s: s.value)
def test_every_registered_stage_is_accepted_by_the_api(stage):
    assert ReprocessRequest(stages=[stage.value]).stages == [stage.value]


def test_the_api_schema_enumerates_exactly_the_registry():
    schema = ReprocessRequest.model_json_schema()
    ref = schema["properties"]["stages"]["items"]["$ref"].rsplit("/", 1)[-1]

    assert schema["$defs"][ref]["enum"] == [s.value for s in ReprocessStage]


def test_every_stage_has_a_dispatcher_or_is_a_media_stage():
    """A stage with neither would be accepted by the API and then silently do nothing."""
    from app.api.endpoints.files.reprocess_dispatch import STAGE_DISPATCHERS
    from app.core.pipeline_stages import MEDIA_REQUIRING_STAGES

    covered = set(STAGE_DISPATCHERS) | MEDIA_REQUIRING_STAGES

    assert covered == set(ReprocessStage)
    assert not set(STAGE_DISPATCHERS) & MEDIA_REQUIRING_STAGES


def test_dispatching_an_unregistered_stage_fails_loudly(monkeypatch):
    from app.api.endpoints.files.reprocess_dispatch import dispatch_task_by_name

    monkeypatch.delenv("SKIP_CELERY", raising=False)
    with pytest.raises(ValueError, match="not_a_stage"):
        dispatch_task_by_name("not_a_stage", "00000000-0000-0000-0000-000000000000")
