"""The AI summary inside a transcript export: masked like the transcript, or not exported (#564).

A summary is abstractive, so it restates in the model's own words what the transcript said. The
export therefore masks it under the SAME policy and reveal set the segments were masked with
(``api/endpoints/files/transcript_export.py`` resolves both once). The summary read route
(``summarization._redacted_summary``) has no reveal; an export does, so the one difference is
that a category the viewer is allowed to reveal in the transcript is not masked in the summary
either, otherwise the document would disagree with itself.

``mask_summary`` raises :class:`SummaryMaskingUnavailableError` when a detector feeding an
enabled category could not run; this module lets it propagate so the caller answers 503. A
summary-less document is never the fallback: it would read as "this file has no summary".
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

from app.core.redaction_config import EffectiveRedactionConfig
from app.services.redaction.summary_redaction import mask_summary
from app.services.summaries.summary_envelope import ordered_sections


def summary_for_export(
    summary_data: Mapping[str, Any] | None,
    cfg: EffectiveRedactionConfig | None,
    reveal: set[str],
) -> dict[str, Any] | None:
    """The summary to write into an export, masked; ``None`` when there is nothing to write.

    "Nothing" is no stored summary or one with no section to print (every value empty), so a
    document never carries an empty ``## Summary`` heading.

    Args:
        summary_data: ``media_file.summary_data`` as stored (never mutated).
        cfg: The viewer's effective policy, ``None`` for "no policy".
        reveal: Categories the viewer may see unmasked in this export.

    Raises:
        SummaryMaskingUnavailableError: A detector feeding an enabled category could not run.
    """
    if not summary_data or not ordered_sections(summary_data):
        return None
    if cfg is None:
        return dict(summary_data)
    effective = dataclasses.replace(cfg, enabled_categories=cfg.enabled_categories - reveal)
    return mask_summary(dict(summary_data), effective)


def template_stamp(summary: Mapping[str, Any]) -> dict[str, Any] | None:
    """``metadata.template`` (which note template and prompt text made the summary), if stamped."""
    metadata = summary.get("metadata")
    stamp = metadata.get("template") if isinstance(metadata, Mapping) else None
    return dict(stamp) if isinstance(stamp, Mapping) else None


def template_name(summary: Mapping[str, Any]) -> str | None:
    """The stamped template's name when it is a non-empty string."""
    stamp = template_stamp(summary)
    name = stamp.get("name") if stamp else None
    return name if isinstance(name, str) and name.strip() else None
