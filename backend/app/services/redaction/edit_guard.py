"""Refuse a segment edit that would write a mask over the stored original.

A transcript read returns the masked rendering of a segment, and the editor opens on exactly
that text. Saving it unchanged-but-for-a-typo would replace the original with its mask, and the
original is the only copy (``spans.py``: masking is a read-time transform, never a rewrite).

The check is on the masked fragments, not on the whole text: an edit is refused when it carries
a placeholder the stored text does not already contain, for any span the editor's policy masks.
Pure, so the API process and tests share it.
"""

from __future__ import annotations

from app.core import redaction_defaults
from app.services.redaction.spans import RedactionSpan
from app.services.redaction.spans import placeholder


def echoed_mask_fragments(
    stored_text: str, new_text: str, applied_spans: list[dict], style: str
) -> list[str]:
    """Return the mask fragments ``new_text`` carries that ``stored_text`` does not.

    Args:
        stored_text: The segment's stored (unmasked) text.
        new_text: The text the editor submitted.
        applied_spans: The spans the editor's policy masked in ``stored_text``, as
            ``RedactionService.mask_segment`` returns them.
        style: The editor's mask style.

    Returns:
        The fragments to refuse on, empty when the edit is safe to write.
    """
    fragments = {redaction_defaults.REDACTION_LLM_FAILSAFE_TEXT}
    fragments.update(placeholder(stored_text, RedactionSpan(**s), style) for s in applied_spans)
    return sorted(f for f in fragments if f in new_text and f not in stored_text)
