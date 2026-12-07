"""The content types a summary prompt may carry: one definition for every place that checks it.

A note template is a ``SummaryPrompt`` and its ``content_type`` says what kind of recording it is
for (``docs/design/v0100_plan.md`` section 10.4). The create/update validators, the
``/prompts/by-content-type`` browse route and the seed registry all read this module, so a type
added here is accepted everywhere at once and none of them can drift from another.
"""

from __future__ import annotations

#: Types a person picks per recording. Each has at most one system default (the partial unique
#: index ``unique_system_default_per_content_type``).
SELECTABLE_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "general",
        "meeting",
        "standup",
        "one_on_one",
        "interview",
        "podcast",
        "documentary",
        "qa_panel",
    }
)

#: Types that exist for a pipeline step, never offered as a summary style: the speaker-ID prompt.
INTERNAL_CONTENT_TYPES: frozenset[str] = frozenset({"speaker_identification"})

#: What a ``SummaryPrompt`` row may hold.
ALLOWED_CONTENT_TYPES: frozenset[str] = SELECTABLE_CONTENT_TYPES | INTERNAL_CONTENT_TYPES

CONTENT_TYPE_FIELD_DESCRIPTION = "Content type: " + ", ".join(sorted(ALLOWED_CONTENT_TYPES))
