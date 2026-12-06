"""Redaction detectors (wordlist, engine PII and toxicity, LLM)."""

from __future__ import annotations

from app.core import redaction_defaults
from app.engine_client import text as text_client


def engine_timeout_s(priority: text_client.Priority) -> float:
    """The gRPC deadline of one detector call to the engine, by admission class.

    A person waits on an ``INTERACTIVE`` call (a segment edit, a search page, a chat turn), so
    it gets the short bound; a worker's scan gets the long one.
    """
    if priority == text_client.INTERACTIVE:
        return redaction_defaults.REDACTION_ENGINE_TIMEOUT_INTERACTIVE_S
    return redaction_defaults.REDACTION_ENGINE_TIMEOUT_BULK_S


class DetectorUnavailableError(RuntimeError):
    """A detector could not run **at all**, so the text was never examined.

    Three outcomes have to stay distinguishable and only two of them used to be:

    ===========================  ========================================
    Outcome                      How it is reported
    ===========================  ========================================
    ran, found nothing           returns ``[]``
    ran, then raised             raises (recorded in ``failures``)
    could not run                raises **this** (``failures`` + ``unavailable``)
    ===========================  ========================================

    The third used to be the first. ``pii_presidio._get_analyzer`` (the in-process
    Presidio before the engine ran it) caught an absent or unbuildable Presidio,
    logged "PII detection disabled" and returned ``None``; ``detect_pii`` then
    returned ``[]`` — indistinguishable from a clean segment. Today the same
    outcome is an engine that does not serve the role or the model. Issue #324's ``failures`` sink exists precisely to separate
    "found nothing" from "could not look", but it only ever saw exceptions that
    escaped a detector, and an absent Presidio escaped nothing. Measured on the
    real detector layer with only the analyzer removed, a user who had
    **enabled** ``pii`` still got chunks sent to their LLM provider unmasked
    while ``mask_chunks`` reported ``was_masked=True``.

    Unavailability and failure are then handled differently on purpose:

    * A **masker** treats both as "could not look" and withholds the text, via
      :func:`~app.services.redaction.config.blocking_detector_failures` — and
      only when the dead detector feeds a category that user actually masks, so
      a CPU-only deployment that never asked for PII loses nothing.
    * :meth:`RedactionService.detect_and_store` treats a failure as ``FAILED``
      (the scan is worth re-running) and unavailability as a **skip**. Re-running
      will not install the missing dependency, and ``FAILED`` is not inert:
      ``llm_guard.resolve_llm_masking`` raises a *non-retryable*
      ``RedactionNotReadyError`` on it, so marking every file ``FAILED`` on a
      deployment whose engine simply does not serve PII would permanently break
      summarization, speaker identification and topic extraction for every user
      with ``redact_before_llm`` on.
    """
