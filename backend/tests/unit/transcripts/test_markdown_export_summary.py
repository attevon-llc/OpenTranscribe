"""The Markdown export carries the AI summary (issue #564, plan v0.10.0 section 11.1).

The expected document is written by hand: it pins the layout (``# Title``, ``## Summary`` with
sections in ``summary_envelope.ordered_sections`` order, ``## Transcript``), the front matter's
``summary_template`` key, and that a hostile title, template name or summary leaf (``# heading``,
``---``, ``: "``) can neither break the YAML nor become Markdown structure.
"""

from __future__ import annotations

import json
from datetime import UTC
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from app.core.redaction_config import EffectiveRedactionConfig
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment
from app.services.redaction.summary_redaction import SummaryMaskingUnavailableError
from app.services.summaries.summary_envelope import ordered_sections
from app.services.transcripts.transcript_export_markdown import MarkdownMeta
from app.services.transcripts.transcript_export_service import build_export_content
from app.services.transcripts.transcript_export_summary import summary_for_export
from app.services.transcripts.transcript_export_summary_markdown import render_summary_markdown

pytestmark = pytest.mark.unit

SHAPES = Path(__file__).resolve().parents[2] / "fixtures" / "summary_shapes"

SUMMARY = {
    "bluf": "# Budget cut agreed",
    "brief_summary": 'Costs are *up*.\nSecond line: "quoted"',
    "key_decisions": ["---", 'Defer: "two" releases'],
    "action_items": [{"item": "Update roadmap", "owner": "Sarah", "due_date": ""}],
    "agenda": {"opening": "welcome", "items": ["one", "two"]},
    "content_type_detected": "meeting",
    "metadata": {
        "provider": "vllm",
        "template": {
            "uuid": "0192f3a1-0000-7000-8000-0000000000aa",
            "name": 'Stand"up: weekly # one',
            "content_type": "standup",
            "prompt_text_sha256": "a" * 64,
        },
    },
}

GOLDEN = """\
---
title: "Q4 Budget Review"
participants: ["SPEAKER_00"]
language: "en"
summary_template: "Stand\\"up: weekly # one"
redacted: false
---

# Q4 Budget Review

## Summary

### BLUF

\\# Budget cut agreed

### Summary

Costs are \\*up\\*.
Second line: "quoted"

### Key Decisions

- \\---
- Defer: "two" releases

### Action Items

- **item**: Update roadmap; **owner**: Sarah

### Agenda

- **opening**: welcome
- **items**:
  - one
  - two

## Transcript

**SPEAKER\\_00** [00:00:15]
Hello there.
"""


def _build(summary, **overrides) -> str:
    segments = [
        TranscriptSegment(start_time=15.0, end_time=20.0, text="Hello there.", speaker_id=1)
    ]
    return build_export_content(
        export_format="md",
        segments=segments,
        speakers=[Speaker(id=1, name="SPEAKER_00")],
        comments=[],
        include_comments=False,
        markdown_meta=MarkdownMeta(title="Q4 Budget Review", language="en"),
        summary=summary,
        **overrides,
    )


def _front_matter(document: str) -> dict:
    block = document.split("\n---\n", 1)[0][4:]
    loaded = yaml.safe_load(block)
    assert isinstance(loaded, dict)
    return loaded


def test_the_document_with_a_summary_matches_the_hand_written_golden() -> None:
    assert _build(SUMMARY) == GOLDEN


def test_the_front_matter_parses_and_names_the_template_exactly() -> None:
    parsed = _front_matter(_build(SUMMARY))
    assert parsed["summary_template"] == 'Stand"up: weekly # one'
    assert parsed["redacted"] is False


def test_without_a_summary_the_document_is_unchanged() -> None:
    document = _build(None)
    assert "## Summary" not in document
    assert "## Transcript" not in document
    assert "summary_template" not in _front_matter(document)


def test_a_summary_with_nothing_to_print_adds_no_heading() -> None:
    empty = {"bluf": "", "action_items": [], "metadata": {"template": {"name": "T"}}}
    document = _build(empty)
    assert "## Summary" not in document
    assert "summary_template" not in _front_matter(document)


def test_an_unstamped_summary_has_no_template_key() -> None:
    assert "summary_template" not in _front_matter(_build({"bluf": "x"}))


@pytest.mark.parametrize("shape", sorted(p.stem for p in SHAPES.glob("*.json")))
def test_sections_come_out_in_the_shared_reading_order(shape: str) -> None:
    summary = json.loads((SHAPES / f"{shape}.json").read_text())["summary"]
    rendered = render_summary_markdown(summary) or ""
    headings = [line[4:] for line in rendered.splitlines() if line.startswith("### ")]
    assert headings == [s.title.replace("_", "\\_") for s in ordered_sections(summary)]


def test_a_hostile_nested_key_and_a_deep_value_cannot_open_structure() -> None:
    nested: dict = {"a": "leaf"}
    for _ in range(12):
        nested = {"# k\n---": nested}
    rendered = render_summary_markdown({"bluf": "b", "x": nested}) or ""
    headings = [line for line in rendered.splitlines() if line.startswith("#")]
    assert headings == ["## Summary", "### BLUF", "### X"]
    assert not any(line.strip(" -") == "" and "---" in line for line in rendered.splitlines())


# --- masking of the summary for an export: same policy and reveal set as the segments -------------


def _cfg(**overrides) -> EffectiveRedactionConfig:
    base = {"enabled": True, "enabled_categories": {"profanity"}, "detectors": {"wordlist"}}
    return EffectiveRedactionConfig(**{**base, **overrides})


def test_the_summary_is_masked_under_the_viewers_policy() -> None:
    masked = summary_for_export({"bluf": "this is damn bad"}, _cfg(), set())
    assert masked is not None
    assert "damn" not in masked["bluf"]


def test_a_category_the_viewer_may_reveal_is_revealed_in_the_summary_too() -> None:
    revealed = summary_for_export({"bluf": "this is damn bad"}, _cfg(), {"profanity"})
    assert revealed == {"bluf": "this is damn bad"}


def test_an_unrevealed_category_stays_masked_when_another_is_revealed() -> None:
    cfg = _cfg(enabled_categories={"profanity", "pii"})
    masked = summary_for_export({"bluf": "this is damn bad"}, cfg, {"pii"})
    assert masked is not None
    assert "damn" not in masked["bluf"]


def test_nothing_is_returned_for_an_absent_or_empty_summary() -> None:
    assert summary_for_export(None, _cfg(), set()) is None
    assert summary_for_export({}, _cfg(), set()) is None
    assert summary_for_export({"bluf": " ", "metadata": {"a": 1}}, _cfg(), set()) is None


def test_a_masking_outage_propagates_and_is_never_a_summary_less_export(monkeypatch) -> None:
    def down(summary, cfg):
        raise SummaryMaskingUnavailableError("pii detector down")

    monkeypatch.setattr("app.services.transcripts.transcript_export_summary.mask_summary", down)
    with pytest.raises(SummaryMaskingUnavailableError):
        summary_for_export({"bluf": "x"}, _cfg(), set())


def test_the_exported_at_timestamp_still_arrives_through_the_meta() -> None:
    meta = MarkdownMeta(title="T", exported_at=datetime(2026, 12, 7, 1, 2, 3, tzinfo=UTC))
    segments = [TranscriptSegment(start_time=0.0, end_time=1.0, text="hi", speaker_id=None)]
    document = build_export_content(
        export_format="md",
        segments=segments,
        speakers=[],
        comments=[],
        include_comments=False,
        markdown_meta=meta,
        summary={"bluf": "b"},
    )
    assert _front_matter(document)["exported_at"] == "2026-12-07T01:02:03Z"
