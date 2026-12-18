"""A selective reprocess stage list is honoured by the speaker-attribute dispatch (E-3)."""

from unittest.mock import patch

import pytest

from app.core.enums import PostProcessingState
from app.tasks.transcription.enrich import _dispatch_speaker_attributes

_TARGET = "app.tasks.speakers.speaker_attribute_task.dispatch_speaker_attribute_pipeline"


@pytest.mark.parametrize(
    "stages", [["analytics"], ["summarization", "topic_extraction"], ["speaker_clustering"], []]
)
def test_stage_list_without_speaker_llm_dispatches_no_speaker_work(stages):
    with patch(_TARGET) as dispatch:
        plan = _dispatch_speaker_attributes("f-uuid", 1, stages)
    dispatch.assert_not_called()
    assert plan == {}


def test_speaker_llm_stage_dispatches_with_llm_requested():
    with patch(_TARGET, return_value="attributes") as dispatch:
        plan = _dispatch_speaker_attributes("f-uuid", 1, ["speaker_llm"])
    dispatch.assert_called_once_with("f-uuid", 1, llm_requested=True)
    assert len(plan) == 1


def test_full_run_still_dispatches():
    with patch(_TARGET, return_value="attributes") as dispatch:
        plan = _dispatch_speaker_attributes("f-uuid", 1, None)
    dispatch.assert_called_once_with("f-uuid", 1, llm_requested=False)
    assert list(plan.values()) == [PostProcessingState.QUEUED]
