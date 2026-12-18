"""The columns a bulk ``UPDATE`` writes to withdraw a speaker's recommendation.

The SQL twin of ``utils.speaker_identity_source``'s per-row recorders; it names ``Speaker``
columns, so it lives above the model layer.
"""

from typing import Any

from sqlalchemy import case

from app.models.speaker import Speaker


def cleared_suggestion_values(where: Any = None) -> dict[str, Any]:
    """The columns a BULK ``UPDATE ... SET`` changes to withdraw a recommendation.

    ``suggested_name``, ``suggestion_source``, ``confidence`` and ``suggestion_detail`` always
    clear together. ``where`` is an optional SQL condition: rows that satisfy it are cleared and
    the others keep their value (the purge clears a voiceprint suggestion and keeps an LLM one).
    ``None`` clears unconditionally.
    """
    columns = {
        "suggested_name": Speaker.suggested_name,
        "suggestion_source": Speaker.suggestion_source,
        "confidence": Speaker.confidence,
        "suggestion_detail": Speaker.suggestion_detail,
    }
    if where is None:
        return dict.fromkeys(columns)
    return {name: case((where, None), else_=column) for name, column in columns.items()}
