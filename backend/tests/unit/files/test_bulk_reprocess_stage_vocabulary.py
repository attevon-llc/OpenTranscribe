"""The bulk request names reprocess stages from the one registry, as the single-file route does."""

import pytest
from pydantic import ValidationError

from app.api.endpoints.files.bulk_actions import BulkActionRequest
from app.core.pipeline_stages import ReprocessStage


def test_every_registry_stage_is_accepted():
    request = BulkActionRequest(
        file_uuids=["a"], action="reprocess", stages=[s.value for s in ReprocessStage]
    )
    assert request.stages == list(ReprocessStage)


def test_an_unknown_stage_is_refused():
    with pytest.raises(ValidationError):
        BulkActionRequest(file_uuids=["a"], action="reprocess", stages=["not_a_stage"])
