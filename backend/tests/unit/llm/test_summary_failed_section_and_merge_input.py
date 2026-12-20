"""Characterization of the failed-section placeholder and the labelled merge input.

Pins behaviour that must survive the RA3 S2/S3 rewrite (one placeholder helper, one merge
input helper), asserted through the public-ish seams ``_process_multiple_chunks``,
``_summarize_section`` and ``_combine_sections`` so the tests do not depend on helper names.
"""

from __future__ import annotations

import json
from typing import Any
from unittest import mock

import pytest

from app.services.llm.llm_service import LLMService
from app.services.llm.llm_types import LLMConfig
from app.services.llm.llm_types import LLMProvider
from app.services.llm.llm_types import LLMResponse
from app.services.summaries import llm_summarization

LIST_KEYS = {"key_points", "speakers_in_section", "decisions", "action_items", "topics_discussed"}
MARKER = "SECTION SUMMARIES TO COMBINE"
SECRET = "internal-host.example:8000 secret-detail"


def _service() -> LLMService:
    return LLMService(LLMConfig(provider=LLMProvider.CUSTOM, model="m", base_url="http://x/v1"))


def _collect_sections(service: LLMService, chunks: list[str], **patches: Any) -> list[dict]:
    """Run the fan-out with the merge stubbed and return the sections it would merge."""
    captured: dict[str, list[dict]] = {}

    def _combine(sections: list[dict], *args: Any, **kwargs: Any) -> dict:
        captured["sections"] = sections
        return {}

    with mock.patch.object(service, "_combine_sections", side_effect=_combine):
        with mock.patch.object(service, "_summarize_section", **patches["summarize"]):
            if "as_completed" in patches:
                with mock.patch("concurrent.futures.as_completed", return_value=iter(())):
                    service._process_multiple_chunks(chunks, None, "{transcript}")
            else:
                service._process_multiple_chunks(chunks, None, "{transcript}")
    return captured["sections"]


def _not_processed(num_chunks: int = 3) -> list[dict]:
    return _collect_sections(
        _service(),
        [f"c{i}" for i in range(num_chunks)],
        summarize={"return_value": {"key_points": ["ok"]}},
        as_completed=True,
    )


def _worker_failed(exc: Exception, position: int) -> dict:
    def _summarize(chunk: str, section_num: int, *a: Any, **k: Any) -> dict:
        if section_num == position:
            raise exc
        return {"key_points": ["ok"]}

    return _collect_sections(_service(), ["a", "b", "c"], summarize={"side_effect": _summarize})[
        position - 1
    ]


def _unparseable(section_num: int) -> dict:
    service = _service()
    with (
        mock.patch.object(
            service,
            "chat_completion",
            return_value=LLMResponse(content="not json", finish_reason="stop"),
        ),
        mock.patch("json_repair.loads", return_value=""),
    ):
        return service._summarize_section("chunk", section_num, 5, None, "{transcript}")


def test_three_placeholders_share_keys_and_shape():
    placeholders = [
        _not_processed()[0],
        _worker_failed(TimeoutError("x"), 2),
        _unparseable(3),
    ]
    for placeholder in placeholders:
        assert set(placeholder) == LIST_KEYS | {"_error"}
        assert placeholder["_error"] is True
        assert len(placeholder["key_points"]) == 1
        assert isinstance(placeholder["key_points"][0], str)
        for key in LIST_KEYS - {"key_points"}:
            assert placeholder[key] == []
    reasons = {p["key_points"][0].split(":", 1)[1] for p in placeholders}
    assert len(reasons) == 3


def test_placeholder_names_one_based_section_number():
    for idx, slot in enumerate(_not_processed(3)):
        assert f"Section {idx + 1}" in slot["key_points"][0]
    assert "Section 2" in _worker_failed(RuntimeError("x"), 2)["key_points"][0]
    assert "Section 4" in _unparseable(4)["key_points"][0]
    assert "Section 1" in _unparseable(1)["key_points"][0]


def test_prefilled_slots_are_overwritten_on_success():
    sections = _collect_sections(
        _service(),
        ["a", "b", "c"],
        summarize={"side_effect": lambda chunk, n, *a, **k: {"key_points": [f"real {n}"]}},
    )
    assert sections == [{"key_points": [f"real {n}"]} for n in (1, 2, 3)]


def test_failed_worker_keeps_placeholder_and_neighbours_succeed():
    def _summarize(chunk: str, n: int, *a: Any, **k: Any) -> dict:
        if n == 2:
            raise ValueError("boom")
        return {"key_points": [f"real {n}"]}

    sections = _collect_sections(_service(), ["a", "b", "c"], summarize={"side_effect": _summarize})
    assert sections[0] == {"key_points": ["real 1"]}
    assert sections[2] == {"key_points": ["real 3"]}
    assert sections[1]["_error"] is True


def test_worker_failure_names_exception_class_never_its_message():
    placeholder = _worker_failed(ConnectionError(SECRET), 2)
    text = json.dumps(placeholder)
    assert "ConnectionError" in placeholder["key_points"][0]
    assert SECRET not in text
    assert "internal-host" not in text
    assert "8000" not in text


@pytest.mark.parametrize("sections_count", [1, 3])
def test_merge_input_starts_with_marker_and_json_parses_to_labelled_list(sections_count: int):
    service = _service()
    sections = [{"key_points": [f"point {i}"], "decisions": []} for i in range(sections_count)]
    with mock.patch.object(
        service,
        "chat_completion",
        return_value=LLMResponse(content='{"bluf": "x"}', finish_reason="stop"),
    ) as chat:
        service._combine_sections(sections, None, "{transcript}", sections_count)

    user = chat.call_args.args[0][1]["content"]
    assert user.startswith(MARKER)
    head, _, body = user.partition("\n")
    lowered = head.lower()
    assert "independent" in lowered and "chronolog" in lowered
    assert body == json.dumps(json.loads(body), indent=2)
    assert json.loads(body) == [
        {"section": i, "of": sections_count, "summary": s} for i, s in enumerate(sections, start=1)
    ]


def test_failed_section_placeholder_is_labelled_like_any_other():
    service = _service()
    failed = _unparseable(2)
    sections = [{"key_points": ["ok"]}, failed]
    with mock.patch.object(
        service,
        "chat_completion",
        return_value=LLMResponse(content='{"bluf": "x"}', finish_reason="stop"),
    ) as chat:
        service._combine_sections(sections, None, "{transcript}", 2)

    body = chat.call_args.args[0][1]["content"].partition("\n")[2]
    assert json.loads(body)[1] == {"section": 2, "of": 2, "summary": failed}


def test_merge_input_goes_in_transcript_field_and_speaker_data_serialized():
    service = _service()
    speakers = {"S1": "Ann"}
    with mock.patch.object(
        service,
        "chat_completion",
        return_value=LLMResponse(content='{"bluf": "x"}', finish_reason="stop"),
    ) as chat:
        service._combine_sections(
            [{"key_points": ["a"]}], speakers, "T[{transcript}]S[{speaker_data}]", 1
        )

    user = chat.call_args.args[0][1]["content"]
    assert user.startswith("T[" + MARKER)
    assert user.endswith("S[" + json.dumps(speakers, indent=2) + "]")


def test_module_exposes_merge_rules_naming_error_key():
    assert "_error" in llm_summarization.SECTION_MERGE_RULES
