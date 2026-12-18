"""Markdown transcript builder: YAML front matter plus escaped, speaker-labelled turns (#564).

A pure function of already-masked data and caller labels (no DB, no session, no clock: the
export timestamp arrives in :class:`MarkdownMeta`), so a batch collector can reuse it.

Two safety rules carry the design (``transcript_export_markdown_text``). Every YAML scalar is
written by ``yaml_scalar``, so a title with a colon, quote, ``#``, leading dash or newline cannot
break a vault's front matter; and every piece of transcript text is escaped so a segment saying
``# not a heading`` or ``---`` cannot become Markdown structure.

When the caller passes a (masked) summary the document reads ``# Title``, ``## Summary`` (its
sections in ``summary_envelope.ordered_sections`` order, drawn by
``transcript_export_summary_markdown``), then ``## Transcript``, and the front matter names the
template (``summary_template``). Without a summary the document is exactly what it was before.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import Any

from app.services.transcripts.transcript_export_markdown_text import escape_inline
from app.services.transcripts.transcript_export_markdown_text import escape_line
from app.services.transcripts.transcript_export_markdown_text import yaml_scalar
from app.services.transcripts.transcript_export_summary import template_name
from app.services.transcripts.transcript_export_summary_markdown import render_summary_markdown
from app.services.transcripts.transcript_export_turns import Turn
from app.services.transcripts.transcript_export_turns import comment_position
from app.services.transcripts.transcript_export_turns import format_clock
from app.services.transcripts.transcript_export_turns import merge_by_timestamp


@dataclass(frozen=True)
class MarkdownMeta:
    """Document-level facts for the front matter. ``None`` omits the key."""

    title: str
    recorded_date: str | None = None
    date_source: str | None = None
    duration_seconds: float | None = None
    language: str | None = None
    file_uuid: str | None = None
    exported_at: datetime | None = None
    redacted: bool = False


def _front_matter(
    meta: MarkdownMeta, participants: list[str], summary_template: str | None = None
) -> str:
    lines = [f"title: {yaml_scalar(meta.title)}"]
    if meta.recorded_date:
        lines.append(f"date: {yaml_scalar(meta.recorded_date)}")
        if meta.date_source:
            lines.append(f"date_source: {yaml_scalar(meta.date_source)}")
    if meta.duration_seconds is not None:
        lines.append(f"duration: {yaml_scalar(format_clock(meta.duration_seconds))}")
    if participants:
        lines.append("participants: [" + ", ".join(yaml_scalar(p) for p in participants) + "]")
    if meta.language:
        lines.append(f"language: {yaml_scalar(meta.language)}")
    if meta.file_uuid:
        lines.append(f"opentranscribe_uuid: {yaml_scalar(meta.file_uuid)}")
    if meta.exported_at is not None:
        stamp = meta.exported_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(f"exported_at: {yaml_scalar(stamp)}")
    if summary_template:
        lines.append(f"summary_template: {yaml_scalar(summary_template)}")
    lines.append(f"redacted: {'true' if meta.redacted else 'false'}")
    return "---\n" + "\n".join(lines) + "\n---"


def _turn_block(turn: Turn, include_timestamps: bool, include_speakers: bool) -> str:
    parts = []
    if include_speakers:
        parts.append(f"**{escape_inline(turn.speaker)}**")
    if include_timestamps:
        parts.append(f"[{format_clock(turn.start)}]")
    body = "\n".join(escape_line(line) for line in turn.text.splitlines() or [""])
    header = " ".join(parts)
    return f"{header}\n{body}" if header else body


def _comment_block(row: dict[str, Any], label: str) -> str:
    lines = str(row["text"]).splitlines() or [""]
    at = "" if row["timestamp"] is None else f" [{format_clock(row['timestamp'])}]"
    head = (
        f"> **{escape_inline(label)}** — {escape_inline(str(row['user_name']))}"
        f"{at}: {escape_inline(lines[0])}"
    )
    return "\n".join([head, *(f"> {escape_line(line)}" for line in lines[1:])])


def build_markdown(
    turns: list[Turn],
    comment_rows: list[dict[str, Any]],
    meta: MarkdownMeta,
    *,
    include_timestamps: bool,
    include_speakers: bool,
    user_comment_label: str,
    default_speaker_label: str,
    summary: Mapping[str, Any] | None = None,
) -> str:
    """Render ``turns`` (+ comments) as a Markdown document with YAML front matter.

    ``summary`` must already be masked for the viewer; it is written between the title and the
    transcript when it has at least one section.
    """
    participants: list[str] = []
    if include_speakers:
        for turn in turns:
            if turn.speaker != default_speaker_label and turn.speaker not in participants:
                participants.append(turn.speaker)

    blocks = merge_by_timestamp(
        [(t.start, _turn_block(t, include_timestamps, include_speakers)) for t in turns],
        [(comment_position(c), _comment_block(c, user_comment_label)) for c in comment_rows],
    )
    heading = "# " + escape_inline(" ".join(meta.title.split()))
    summary_md = render_summary_markdown(summary) if summary else None
    template = template_name(summary) if summary and summary_md else None
    front_matter = _front_matter(meta, participants, template)
    document = [front_matter, heading]
    if summary_md:
        document += [summary_md, "## Transcript"]
    document += blocks
    return "\n\n".join(document) + "\n"
