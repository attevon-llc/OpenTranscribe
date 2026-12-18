"""The ``## Summary`` part of a Markdown export (#564).

Reading order comes from :func:`summary_envelope.ordered_sections`, the one statement shared with
the summary card, so a note reads the same on screen and in a vault. A summary is free-form JSON
(a custom template may ask for any shape), so values are drawn generically: text as paragraphs,
lists as bullets, objects as ``**key**: value`` bullets, nested by indentation. Every string is
escaped (``transcript_export_markdown_text``) because the model wrote it.

A pure function of an already-masked summary dict: no database, no clock.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from app.services.summaries.summary_envelope import ordered_sections
from app.services.transcripts.transcript_export_markdown_text import escape_inline
from app.services.transcripts.transcript_export_markdown_text import escape_line

#: Nesting beyond this is written as compact JSON rather than recursed into.
_MAX_DEPTH = 6

_Scalar = str | int | float | bool


def _is_scalar(value: Any) -> bool:
    return isinstance(value, _Scalar)


def _scalar_text(value: _Scalar, *, leading: bool = False) -> str:
    """One line of text; ``leading`` also escapes a marker that would make the LINE a block."""
    text = "true" if value is True else "false" if value is False else str(value)
    flat = " ".join(text.split())
    return escape_line(flat) if leading else escape_inline(flat)


def _label(key: object) -> str:
    """A key as bold inline text on one line."""
    return f"**{escape_inline(' '.join(str(key).split()))}**"


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return isinstance(value, list | tuple | dict) and not value


def _compact(value: Any) -> str:
    return escape_inline(json.dumps(value, ensure_ascii=False, separators=(", ", ": ")))


def _entry(key: object, value: Any, indent: str, depth: int) -> list[str]:
    name = _label(key)
    if _is_scalar(value):
        return [f"{indent}- {name}: {_scalar_text(value)}"]
    return [f"{indent}- {name}:", *_children(value, indent + "  ", depth + 1)]


def _item(value: Any, indent: str, depth: int) -> list[str]:
    if _is_scalar(value):
        return [f"{indent}- {_scalar_text(value, leading=True)}"]
    if isinstance(value, Mapping):
        entries = [(k, v) for k, v in value.items() if not _is_empty(v)]
        inline = "; ".join(f"{_label(k)}: {_scalar_text(v)}" for k, v in entries if _is_scalar(v))
        nested = [(k, v) for k, v in entries if not _is_scalar(v)]
        lines = [f"{indent}- {inline}" if inline else f"{indent}-"]
        for key, child in nested:
            lines.extend(_entry(key, child, indent + "  ", depth + 1))
        return lines
    return [f"{indent}-", *_children(value, indent + "  ", depth + 1)]


def _children(value: Any, indent: str, depth: int) -> list[str]:
    if depth > _MAX_DEPTH:
        return [f"{indent}- {_compact(value)}"]
    if isinstance(value, Mapping):
        lines: list[str] = []
        for key, child in value.items():
            if not _is_empty(child):
                lines.extend(_entry(key, child, indent, depth))
        return lines
    if isinstance(value, list | tuple):
        lines = []
        for child in value:
            if not _is_empty(child):
                lines.extend(_item(child, indent, depth))
        return lines
    return [f"{indent}- {_scalar_text(value, leading=True)}"] if _is_scalar(value) else []


def _section_body(value: Any) -> str:
    if isinstance(value, str):
        return "\n".join(escape_line(line) for line in value.strip().splitlines())
    return (
        _scalar_text(value, leading=True)
        if _is_scalar(value)
        else "\n".join(_children(value, "", 0))
    )


def render_summary_markdown(summary: Mapping[str, Any]) -> str | None:
    """``## Summary`` plus one ``###`` section per part of ``summary``, or ``None`` if empty."""
    sections = ordered_sections(summary)
    if not sections:
        return None
    blocks = ["## Summary"]
    for section in sections:
        body = _section_body(section.value)
        if body:
            title = escape_inline(" ".join(section.title.split()))
            blocks.append(f"### {title}\n\n{body}")
    return "\n\n".join(blocks) if len(blocks) > 1 else None
