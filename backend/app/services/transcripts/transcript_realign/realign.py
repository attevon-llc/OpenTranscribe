"""Decide the word timings of an edited segment: the engine's, or a visible "not re-aligned".

An edit clears ``segment.words`` (the old timings describe the old text). This module turns
the engine's ``Align`` answer into the stored words, and says why when it cannot. The marker for
"not re-aligned" is an empty list: ``None`` is a segment whose timings are cleared and not yet
decided, ``[]`` one for which re-alignment was tried or ruled out. Both read as "no timings" to
``spans.strict_word_offsets``, so media redaction refuses either; only the empty list tells the
caller the wait is over.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from app.engine_client.align import AlignedWord
from app.engine_client.align import align_span
from app.engine_client.errors import EngineFeatureMissingError
from app.engine_client.errors import EngineMediaError
from app.engine_client.errors import EnginePreconditionError
from app.services.redaction.spans import StaleWordTimingsError
from app.services.redaction.spans import strict_word_offsets
from app.services.transcripts.transcript_realign.repository import Target

logger = logging.getLogger(__name__)

#: Stored when re-alignment was ruled out or failed for good.
NOT_REALIGNED: list[dict[str, object]] = []

#: The deadline of one ``Align`` call; a segment is seconds of audio.
ALIGN_DEADLINE_S = 30.0

Aligner = Callable[..., tuple[list[AlignedWord], str]]


@dataclass(frozen=True)
class Outcome:
    """What to store for the segment, and why when it is not the engine's words."""

    words: list[dict[str, object]]
    reason: str = ""

    @property
    def aligned(self) -> bool:
        """Whether the words are the engine's."""
        return bool(self.words)


def realign(
    target: Target, languages: tuple[str, ...], *, aligner: Aligner = align_span
) -> Outcome:
    """The words to store for ``target``.

    Transient engine failures propagate so the task can retry; everything that cannot succeed by
    retrying returns :data:`NOT_REALIGNED` with the reason: a missing feature, a language the
    engine has no alignment model for (``MODEL_NOT_SERVED``) and audio the engine cannot align
    to this text (``INVALID_ARGUMENT``). Any other precondition failure (a model revision
    mismatch) is the operator's and propagates. A reason names an exception's class, never its
    message: the messages quote transcript words or the request, and the reason is logged and
    kept in the task result.
    """
    language = target.language.lower()
    if not target.text.strip():
        return Outcome([])
    if language not in languages:
        return Outcome(NOT_REALIGNED, f"forced alignment is off for language {language!r}")
    try:
        words, word_timing = aligner(
            key=target.storage_path,
            audio_stream_index=target.audio_stream_index,
            start_s=target.start_s,
            end_s=target.end_s,
            text=target.text,
            language=language,
            deadline_s=ALIGN_DEADLINE_S,
        )
    except EngineFeatureMissingError:
        return Outcome(NOT_REALIGNED, "the engine does not serve span alignment (media.align)")
    except EnginePreconditionError as exc:
        if exc.reason != "MODEL_NOT_SERVED":
            raise
        return Outcome(NOT_REALIGNED, f"the engine has no alignment model for {language!r}")
    except EngineMediaError as exc:
        return Outcome(
            NOT_REALIGNED,
            f"the engine cannot align this audio to this text ({type(exc).__name__})",
        )
    stored = [{"word": w.word, "start": w.start, "end": w.end, "probability": 0.0} for w in words]
    try:
        strict_word_offsets(target.text, stored)
    except StaleWordTimingsError as exc:
        return Outcome(
            NOT_REALIGNED, f"the engine's words do not cover the text ({type(exc).__name__})"
        )
    if any(not (target.start_s <= w.start < w.end <= target.end_s + 1e-6) for w in words):
        return Outcome(NOT_REALIGNED, "the engine's words fall outside the segment")
    logger.info("segment %s re-aligned by %s", target.segment_id, word_timing)
    return Outcome(stored)
