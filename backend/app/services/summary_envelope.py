"""The summary envelope: six known keys every curated template promises, plus free sections.

A note template is a ``SummaryPrompt`` and may ask the model for any JSON (decision D8,
``docs/design/v0100_plan.md`` section 10.2). Everything that reads a summary without knowing
which template made it (the Markdown exporter, the summary card, chat's map tier, the
completion notification) relies on a handful of keys, so a template that is *curated* (its row
has ``envelope_version`` set) guarantees them: :func:`ensure_envelope` adds whichever of the six
the model left out, as empty values, and records which ones it had to invent. It never removes
or rewrites a key the model produced, and it is not applied to a user-authored prompt
(``envelope_version`` NULL), whose output stays exactly as the model wrote it.

:func:`ordered_sections` is the one statement of how a summary reads top to bottom: the known
keys first in a fixed order, then every other top-level key. The Markdown exporter
(``transcript_export_markdown``) calls it, and ``SummaryDisplay.svelte`` mirrors it; both are
held to the shared fixtures in ``tests/fixtures/summary_shapes/``.

Pure functions over plain dicts: no database, no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: ``media_file.summary_schema_version`` of a summary written without the envelope.
LEGACY_SCHEMA_VERSION = 1

#: ``media_file.summary_schema_version`` of a summary the envelope was applied to.
ENVELOPE_SCHEMA_VERSION = 2

#: The known keys in reading order, with the empty value synthesized for each when the
#: model's output lacks it. The values are factories so no two summaries share a list.
_KNOWN: tuple[tuple[str, str, type], ...] = (
    ("bluf", "BLUF", str),
    ("brief_summary", "Summary", str),
    ("key_decisions", "Key Decisions", list),
    ("action_items", "Action Items", list),
    ("follow_up_items", "Follow-up Items", list),
    ("speakers_analysis", "Speakers Analysis", list),
)

ENVELOPE_KEYS: tuple[str, ...] = tuple(key for key, _title, _empty in _KNOWN)

#: Top-level keys that describe the summary rather than say anything in it.
#: ``content_type_detected`` is emitted by the default prompt and read by nothing; it stays a
#: suggestion and is never rendered as a section (plan section 10.6).
_NOT_SECTIONS = frozenset({"metadata", "content_type_detected"})

_TITLES = {key: title for key, title, _empty in _KNOWN}


def ensure_envelope(parsed: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``parsed`` with the six envelope keys present; never mutate or drop anything.

    A key is "missing" when it is absent or ``None``. Each missing key is set to an empty
    value of its kind (``""`` or ``[]``) and its name is appended to
    ``metadata.envelope_filled`` (kept in envelope order, and extended rather than reset when
    the function is applied twice, so it is idempotent). Every other key, and every other
    ``metadata`` entry, is carried over unchanged.

    Args:
        parsed: The parsed model output, with the parser's ``metadata`` block.

    Returns:
        A new dict (a shallow copy: values the model produced are shared, not copied).
    """
    result: dict[str, Any] = dict(parsed)
    metadata = dict(result["metadata"]) if isinstance(result.get("metadata"), Mapping) else {}
    already = metadata.get("envelope_filled")
    filled: list[str] = [str(k) for k in already] if isinstance(already, list) else []

    for key, _title, empty in _KNOWN:
        if result.get(key) is None:
            result[key] = empty()
            if key not in filled:
                filled.append(key)

    metadata["envelope_filled"] = [k for k in ENVELOPE_KEYS if k in filled] + [
        k for k in filled if k not in ENVELOPE_KEYS
    ]
    result["metadata"] = metadata
    return result


@dataclass(frozen=True)
class Section:
    """One top-level part of a summary, in reading order.

    Attributes:
        key: The summary's own key (``action_items``).
        title: Heading text: the fixed title of a known key, else the key Title Cased
            (``qa_panel`` -> ``Qa Panel``).
        value: The value as stored: a string, a list, or an object. How it is drawn (bullets,
            nested bullets) belongs to the renderer.
        known: Whether ``key`` is one of the six envelope keys.
    """

    key: str
    title: str
    value: Any
    known: bool


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list | tuple | dict):
        return len(value) == 0
    return False


def _title_for(key: str) -> str:
    return _TITLES.get(key) or key.replace("_", " ").strip().title()


def ordered_sections(summary: Mapping[str, Any]) -> list[Section]:
    """The sections of ``summary`` in reading order, empty ones left out.

    The six known keys come first, in envelope order; every remaining top-level key follows in
    the order the model emitted it. ``metadata`` and ``content_type_detected`` are never
    sections, and a key whose value is empty (``None``, blank text, ``[]``, ``{}``) is skipped
    so an envelope filler never prints an empty heading.
    """
    sections = [
        Section(key, _title_for(key), summary[key], True)
        for key in ENVELOPE_KEYS
        if key in summary and not _is_empty(summary[key])
    ]
    sections.extend(
        Section(str(key), _title_for(str(key)), value, False)
        for key, value in summary.items()
        if key not in ENVELOPE_KEYS and key not in _NOT_SECTIONS and not _is_empty(value)
    )
    return sections
