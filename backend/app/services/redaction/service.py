"""RedactionService — detection (cached, once per transcript) + read-time masking.

Detection runs ALL expensive detectors unconditionally and caches the spans; enabling
/disabling, categories, style, custom words and allowlist are all applied cheaply at
read time, so toggling never triggers a recompute.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core import redaction_defaults
from app.core.config import settings
from app.core.redaction_config import EffectiveRedactionConfig
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment
from app.services.engine_roles.roles import EngineRole
from app.services.engine_roles.unavailable import RoleUnavailable
from app.services.engine_roles.unavailable import role_unavailable
from app.services.llm.llm_budget import LLMBudgetExceededError
from app.services.llm.llm_usage import llm_usage_run
from app.services.redaction.config import detection_config_for_all
from app.services.redaction.config import detector_language_support
from app.services.redaction.config import normalize_language
from app.services.redaction.detectors import DetectorUnavailableError
from app.services.redaction.detectors import wordlist
from app.services.redaction.engine_waiting import RedactionEngineWaitingError
from app.services.redaction.rescan_coordination import SCAN_COMING
from app.services.redaction.rescan_coordination import finish_scan
from app.services.redaction.rescan_coordination import lock_redaction_status
from app.services.redaction.spans import RedactionSpan
from app.services.redaction.spans import apply_redactions
from app.utils.exception_log_safety import MessageFreeTracebackFilter

logger = logging.getLogger(__name__)
# Detector and masking errors can quote the transcript text they were handed (issue #1022).
logger.addFilter(MessageFreeTracebackFilter())


class RedactionService:
    """Stateless orchestrator. Detector models are process-wide singletons."""

    # ------------------------------------------------------------------ detection
    @staticmethod
    def _apply_segment_spans(
        segments,
        det_cfg,
        tox_scores,
        pii_batch,
        llm_spans_by_idx,
        *,
        run_profanity,
        run_pii,
        failures,
        unavailable,
    ) -> int:
        """Write each segment's spans, and return how many PII spans were found.

        ``pii_batch`` carries PII already analysed in parallel; when it is ``None`` the
        per-segment detector runs PII inline instead, which is the original behaviour.
        """
        pii_count = 0
        for idx, seg in enumerate(segments):
            span_dicts, _ = RedactionService.detect_segment_spans(
                str(seg.text),
                seg.words,
                det_cfg,
                run_profanity=run_profanity,
                run_pii=run_pii and pii_batch is None,
                run_toxicity=False,
                failures=failures,
                unavailable=unavailable,
            )
            if pii_batch is not None:
                span_dicts = span_dicts + [s.model_dump() for s in pii_batch[idx]]
            if idx in llm_spans_by_idx:
                span_dicts = span_dicts + llm_spans_by_idx[idx]
            pii_count += sum(1 for s in span_dicts if s.get("category") == "pii")
            seg.redactions = span_dicts or None
            seg.toxicity = tox_scores[idx]
        return pii_count

    @staticmethod
    def _batch_pii(segments, det_cfg, run_pii, file_id, failures, unavailable, transient):
        """Analyse every segment's PII in the engine, 64 chunks per call, at the bulk class.

        Returns ``(spans_per_segment, run_pii)``. A ``None`` batch means PII did not run: the
        engine could not run it (``unavailable``) or a call failed (``failures`` only), and
        ``run_pii`` comes back ``False`` so no segment is re-analysed one by one. ``transient``
        receives ``"pii"`` -> the role's unavailability when the failure says the role is not
        serving right now.
        """
        if not run_pii:
            return None, run_pii
        from app.services.redaction.detectors import pii_engine

        try:
            batch = pii_engine.detect_pii_batch([(str(s.text), s.words) for s in segments], det_cfg)
            return batch, run_pii
        except DetectorUnavailableError as exc:
            logger.warning("PII detector unavailable for file %s: %s", file_id, exc)
            failures.append("pii")
            unavailable.append("pii")
            return None, False
        except Exception as exc:  # per-detector isolation: recorded in `failures`
            logger.warning("PII detection failed for file %s", file_id, exc_info=True)
            failures.append("pii")
            transient["pii"] = role_unavailable(exc, EngineRole.TEXT_PII)
            return None, False

    @staticmethod
    def detect_segment_spans(
        text: str,
        words: list[dict] | None,
        det_cfg: dict,
        *,
        run_profanity: bool = True,
        run_pii: bool = True,
        run_toxicity: bool = True,
        failures: list[str] | None = None,
        unavailable: list[str] | None = None,
    ) -> tuple[list[dict], dict | None]:
        """Run cached detectors for one segment. Returns (span_dicts, toxicity_scores).

        Curated profanity + PII are cached; custom words / allowlist are read-time.
        Toxicity is a per-segment score dict (no char span). For bulk detection the
        caller sets ``run_toxicity=False`` and batches toxicity separately (faster).
        ``run_*`` flags are gated by per-language detector support.

        Args:
            failures: Optional sink. A detector that could not produce a trustworthy
                result appends its name here so the caller can tell "found nothing"
                apart from "could not look". Detection is cached once and never
                re-run, so a swallowed failure would otherwise be indistinguishable
                from a clean result forever (issue #324). **Every masker reads this
                one** — an unavailable detector is as unsafe as a broken one when
                the next step is posting the text to a provider.
            unavailable: Optional second sink, a SUBSET of ``failures``: detectors
                that could not run at all (dependency/model absent). Only
                ``detect_and_store`` cares, because re-running will not install a
                dependency — see :class:`DetectorUnavailableError`.
        """
        spans: list[RedactionSpan] = []
        # Profanity (curated, user-independent → safe to cache).
        if run_profanity:
            spans.extend(wordlist.find_profanity_spans(text, words))
        # PII (the engine's Presidio-compatible analyzer, GLiNER when configured).
        if run_pii:
            try:
                from app.services.redaction.detectors import pii_engine

                spans.extend(pii_engine.detect_pii(text, words, det_cfg))
            except DetectorUnavailableError as exc:
                logger.warning("PII detector unavailable for a segment: %s", exc)
                if failures is not None:
                    failures.append("pii")
                if unavailable is not None:
                    unavailable.append("pii")
            except Exception:  # per-segment detector isolation: recorded in `failures` below
                logger.warning("PII detection skipped for a segment", exc_info=True)
                if failures is not None:
                    failures.append("pii")
        # Toxicity score (per-segment). Recorded in the same two sinks as PII, but
        # note it can never make a masker withhold text: ``blocking_detector_failures``
        # maps ``toxicity`` to no category, because this detector emits a score and
        # never a span. What its absence costs is the toxic FLAG, which is a coverage
        # fact — hence the sinks — not an unmasked-text fact.
        toxicity: dict | None = None
        if run_toxicity:
            try:
                from app.services.redaction.detectors import toxicity as tox

                toxicity = tox.score_text(text, det_cfg.get("language"))
            except DetectorUnavailableError as exc:
                logger.warning("Toxicity detector unavailable for a segment: %s", exc)
                if failures is not None:
                    failures.append("toxicity")
                if unavailable is not None:
                    unavailable.append("toxicity")
            except Exception:  # per-segment detector isolation: recorded in `failures` below
                # Was ``logger.debug`` and nothing else, so a toxicity-only fault
                # reached neither sink and marked nothing — invisible by construction.
                logger.warning("Toxicity scoring failed for a segment", exc_info=True)
                if failures is not None:
                    failures.append("toxicity")

        return [s.model_dump() for s in spans], toxicity

    @staticmethod
    def _decline_for_unresolvable_language(
        language: str | None, supported: set[str], skipped: dict[str, str]
    ) -> tuple[bool, bool, bool]:
        """Whether to actually RUN profanity/pii/toxicity, and the coverage-honest reason not to.

        ``detector_language_support(None)`` deliberately returns every detector as
        "supported" — that is what keeps ``coverage.py``'s ``relied_on`` computation
        from excusing them (a genuine language skip is a permanent product limit; an
        unresolvable one is not, and must stay a real, reported gap; see that
        function's docstring). But "supported" must NOT be read as "safe to run":
        ``pii_engine`` analyses as ``language="en"``, so actually running these
        detectors here would silently analyze text of unknown language as English
        and then credit it as covered — the exact "fall back to English and record
        full coverage" fail-open ``detector_language_support``'s own docstring warns
        against, one call site removed. So an unresolvable language is marked
        skipped HERE, mutating the caller's ``skipped`` dict with a reason distinct
        from a known-unsupported language, purely so the caller's ``ran``/
        ``redaction_coverage`` stay honest. ``supported`` itself is never touched —
        ``coverage.py`` reads ``detector_language_support`` again, independently, so
        this function's decision cannot leak into whether the gap is excused there.

        Args:
            language: The file's stored (unnormalized) language value.
            supported: ``detector_language_support``'s first return value.
            skipped: ``detector_language_support``'s second return value, mutated in
                place with ``"language_unresolvable"`` entries when applicable.

        Returns:
            ``(run_profanity, run_pii, run_toxicity)``.
        """
        if normalize_language(language) is None:
            for name in ("profanity", "pii", "toxicity"):
                skipped[name] = "language_unresolvable"
        return (
            "profanity" in supported and "profanity" not in skipped,
            "pii" in supported and "pii" not in skipped,
            "toxicity" in supported and "toxicity" not in skipped,
        )

    @staticmethod
    def _raise_if_waiting(waiting_on: RoleUnavailable | None) -> None:
        """Stop the task on a scan left pending for an engine role, so it retries and waits."""
        if waiting_on is not None:
            raise RedactionEngineWaitingError(waiting_on)

    @staticmethod
    def _waiting_role(
        hard_failures: list[str], transient: dict[str, RoleUnavailable | None]
    ) -> RoleUnavailable | None:
        """The role to wait for when EVERY failed detector failed because its role is not serving."""
        roles = [transient.get(name) for name in hard_failures]
        first = roles[0] if roles else None
        return first if all(roles) else None

    @staticmethod
    def _degraded_outcome(
        file_id: int, hard_failures: list[str], waiting_on: RoleUnavailable | None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """The ``(terminal values, result)`` of a scan whose detectors raised.

        A role that is not serving right now (``waiting_on``) is not a verdict on the
        transcript: the scan goes back to PENDING (``llm_guard`` defers on it and retries) and
        the task waits for the role. Anything else is FAILED, because detection runs once and
        marking a degraded pass DONE would record "no PII found" for a transcript nobody
        finished scanning (issue #324). FAILED keeps the file eligible for re-detection and the
        spans that DID succeed are kept; no reader trusts a pending or failed file.
        """
        if waiting_on is not None:
            logger.warning(
                "Redaction detection for file %s is waiting for engine role(s) %s; left pending",
                file_id,
                hard_failures,
            )
            return (
                {"redaction_status": redaction_defaults.REDACTION_STATUS_PENDING},
                {"status": "waiting", "detectors": hard_failures},
            )
        logger.error(
            "Redaction detection for file %s completed with failed detectors %s; "
            "marking FAILED so it is re-run rather than caching an incomplete "
            "result as clean. Partial spans found so far were kept.",
            file_id,
            hard_failures,
        )
        return (
            {"redaction_status": redaction_defaults.REDACTION_STATUS_FAILED},
            {"status": "failed", "reason": "detector_failure", "detectors": hard_failures},
        )

    @staticmethod
    def detect_and_store(db: Session, file_id: int) -> dict:
        """Detect + cache redaction spans for every segment of a file. Idempotent."""
        media = db.query(MediaFile).filter(MediaFile.id == file_id).first()
        if media is None:
            return {"status": "skipped", "reason": "file_not_found"}
        owner_id = int(media.user_id)

        media.redaction_status = redaction_defaults.REDACTION_STATUS_PROCESSING
        db.commit()

        det_cfg = detection_config_for_all()
        det_cfg["language"] = media.language
        # GLiNER (enhanced name detection) is an admin toggle; default from the env constant.
        try:
            from app.services.system.system_settings_service import get_setting_bool

            det_cfg["pii_use_gliner"] = get_setting_bool(
                db, "redaction.pii_use_gliner", settings.REDACTION_PII_USE_GLINER
            )
        except SQLAlchemyError:
            logger.warning(
                "Could not read redaction.pii_use_gliner; using the configured default",
                exc_info=True,
            )
            det_cfg["pii_use_gliner"] = settings.REDACTION_PII_USE_GLINER
        # Language gating: skip detectors that don't support this transcript's language.
        supported, skipped = detector_language_support(media.language)
        run_profanity, run_pii, run_toxicity = RedactionService._decline_for_unresolvable_language(
            media.language, supported, skipped
        )
        # Run LLM detector only if the owner enabled it (it needs their provider).
        run_llm = RedactionService._owner_wants_llm_or_defer(db, media)
        if skipped:
            logger.info(
                "Redaction: skipping detectors %s for file %s (language=%s not supported)",
                sorted(skipped),
                file_id,
                media.language,
            )

        segments = (
            db.query(TranscriptSegment)
            .filter(TranscriptSegment.media_file_id == file_id)
            .order_by(
                TranscriptSegment.start_time,
                TranscriptSegment.end_time,
                TranscriptSegment.id,
            )
            .all()
        )

        # Detectors that RAISED, as opposed to ones deliberately skipped for the
        # transcript's language. Detection is cached once and never re-run, so a
        # swallowed failure would be cached as "nothing found" permanently — a
        # transcript full of PII would look clean forever (issue #324). Anything
        # in here means the cached result is not trustworthy.
        detector_failures: list[str] = []
        # The subset of the above that could not run AT ALL. Subtracted before the
        # FAILED decision below: FAILED means "re-run me", and re-running does not
        # install a missing dependency. See DetectorUnavailableError for why that
        # distinction is load-bearing rather than cosmetic.
        detector_unavailable: list[str] = []
        # Of the detectors that raised, the ones whose engine role is merely not serving RIGHT
        # NOW (loading, draining, busy, unreachable): the value is None for any other failure.
        # Such a scan waits for the role instead of being marked FAILED (see below).
        transient_failures: dict[str, RoleUnavailable | None] = {}

        # Did the LLM detector actually EXAMINE the text? `detect_with_llm` returns `{}` both
        # when a working model found nothing and when the provider raised, so this sink is the
        # only thing that separates them — the same ambiguity, and the same remedy, as the
        # PII/toxicity sinks above (issue #324). Without it, `ran.append("llm")` below recorded
        # a misconfigured provider as full coverage with zero findings.
        llm_failures: list[str] = []
        llm_spans_by_idx: dict[int, list] = {}
        if run_llm:
            llm_spans_by_idx = RedactionService._run_llm_detector(db, media, segments, llm_failures)
            if llm_failures:
                # Reported and recorded as a GAP, never FAILED. `failed` is not an inert label
                # — `llm_guard` turns it into a permanent, NON-retryable refusal that would
                # break summarization, speaker-ID and topic extraction for this file for good.
                # An LLM detector fault is the `DetectorUnavailableError` shape: the provider is
                # absent or misconfigured, and re-running the scan configures nothing. The
                # coverage gap is the fail-closed record, and it is enough — `llm` maps to all
                # four categories, so `uncovered_detectors` reports it for any masking policy
                # and every egress path falls through to inline, fail-closed masking.
                detector_failures.append("llm")
                detector_unavailable.append("llm")

        pii_count = 0
        waiting_on: RoleUnavailable | None = None
        terminal: dict[str, Any]
        result: dict[str, Any]
        try:
            # Batch toxicity scoring across all segments in one model pass (much
            # faster than per-segment). Skipped for unsupported languages.
            tox_scores: list[dict | None] = [None] * len(segments)
            if run_toxicity:
                try:
                    from app.services.redaction.detectors import toxicity as tox

                    tox_scores = tox.score_texts(
                        [str(s.text or "") for s in segments], media.language
                    )
                except DetectorUnavailableError as exc:
                    # No weights on this box. Reported, never FAILED — re-running
                    # downloads nothing, and `failed` is a permanent refusal in
                    # `llm_guard`. `toxicity` is a DEFAULT category, so getting
                    # this arm wrong breaks every redaction-enabled user at once.
                    logger.warning("Toxicity detector unavailable for file %s: %s", file_id, exc)
                    detector_failures.append("toxicity")
                    detector_unavailable.append("toxicity")
                except Exception as exc:  # per-detector isolation: recorded in detector_failures
                    # It ran and threw. Worth re-running, so this one IS a failure.
                    logger.warning("Batch toxicity failed for file %s", file_id, exc_info=True)
                    detector_failures.append("toxicity")
                    transient_failures["toxicity"] = role_unavailable(exc, EngineRole.TEXT_CLASSIFY)

            pii_batch, run_pii = RedactionService._batch_pii(
                segments,
                det_cfg,
                run_pii,
                file_id,
                detector_failures,
                detector_unavailable,
                transient_failures,
            )

            pii_count += RedactionService._apply_segment_spans(
                segments,
                det_cfg,
                tox_scores,
                pii_batch,
                llm_spans_by_idx,
                run_profanity=run_profanity,
                run_pii=run_pii,
                failures=detector_failures,
                unavailable=detector_unavailable,
            )
            # An UNAVAILABLE detector is reported as skipped, not failed — FAILED is
            # not an inert label, and llm_guard turns it into a permanent refusal
            # (see DetectorUnavailableError). The maskers are unaffected either way:
            # they read `failures`, which records unavailability too.
            unavailable = sorted(set(detector_unavailable))
            if unavailable:
                for name in unavailable:
                    skipped[name] = "unavailable"
                logger.warning(
                    "Redaction detection for file %s ran without detectors %s "
                    "(unavailable on this deployment); their categories were NOT "
                    "examined and the cached spans do not cover them.",
                    file_id,
                    unavailable,
                )

            hard_failures = sorted(set(detector_failures) - set(unavailable))
            if hard_failures:
                waiting_on = RedactionService._waiting_role(hard_failures, transient_failures)
                terminal, result = RedactionService._degraded_outcome(
                    file_id, hard_failures, waiting_on
                )
            else:
                # WHICH detectors this scan's spans reflect (v392). Written in the same
                # commit as DONE, because the whole point is that the two must never be
                # read apart: `done` says the scan finished and this says what it looked
                # at. `skipped` already carries both reasons a detector did not run — the
                # transcript's language, and unavailability recorded a few lines above.
                # `list[str]`, matching `media_file.redaction_coverage`'s column type: the
                # comprehension alone infers a three-member Literal, which "llm" is not.
                ran: list[str] = [
                    d
                    for d in ("profanity", "pii", "toxicity")
                    if d in supported and d not in skipped
                ]
                # Only when it actually RETURNED. `run_llm` says the owner asked for it, which
                # is a different question from whether it examined one segment.
                if run_llm and not llm_failures:
                    ran.append("llm")
                terminal = {
                    "redaction_status": redaction_defaults.REDACTION_STATUS_DONE,
                    "redaction_model_version": redaction_defaults.REDACTION_MODEL_VERSION,
                    "redaction_coverage": ran,
                }
                result = {
                    "status": "done",
                    "segments": len(segments),
                    "pii_entities_found": pii_count,
                    "detectors": ",".join(ran),
                    "language": normalize_language(media.language),
                    "skipped_detectors": sorted(skipped),
                }
        except Exception as exc:  # scan-body boundary: marks the file FAILED and reports it
            db.rollback()
            logger.exception("Redaction detection failed for file %s", file_id)
            terminal = {"redaction_status": redaction_defaults.REDACTION_STATUS_FAILED}
            result = {"status": "failed", "error": str(exc)}

        if finish_scan(db, file_id, terminal):
            RedactionService._raise_if_waiting(waiting_on)
            return result
        # An edit re-marked the file ``pending`` while this scan read the old text. The spans
        # just committed address that old text, so the file stays withheld and one more scan
        # reads the edited text. Only an edit writes ``pending``, so this repeats only while
        # edits keep arriving.
        logger.info(
            "Redaction scan of file %s was superseded by a segment edit; re-queued", file_id
        )
        RedactionService.queue_rescan(file_id, owner_id)
        return {"status": redaction_defaults.REDACTION_STATUS_PENDING, "reason": "superseded"}

    @staticmethod
    def queue_rescan(file_id: int, user_id: int) -> bool:
        """Queue a debounced full re-scan after the caller committed ``pending``. Never raises.

        The ``countdown`` (Celery docs, "Calling Tasks" -> "ETA and Countdown") is the
        debounce window: edits to the file inside it ride this scan, because the file is
        already ``pending`` (``rescan_coordination``). A failed publish leaves the file
        ``pending``: withheld rather than read as clean.
        """
        try:
            from app.tasks.redaction.redaction_task import redaction_detect_task

            redaction_detect_task.apply_async(
                kwargs={"file_id": file_id, "user_id": user_id},
                countdown=redaction_defaults.REDACTION_EDIT_RESCAN_DELAY_SECONDS,
            )
        except Exception:  # the pending status stands; it fails closed
            logger.exception("Could not queue redaction re-detection for file %s", file_id)
            return False
        return True

    @staticmethod
    def redetect_edited_segment(
        db: Session, media_file: MediaFile, segment: TranscriptSegment
    ) -> str:
        """Re-detect ONE edited segment, or record that it could not be examined.

        A segment edit invalidates that segment's cached spans — they address
        offsets in text that no longer exists — so the API process re-runs
        detection inline, through the engine at the interactive class, so it meets
        an engine outage like any other caller.

        **The failure mode this exists to prevent is a WRITE.**
        ``detect_segment_spans`` swallows a detector exception and returns the
        spans it did collect, so "found nothing" and "could not look" are the
        same value (issue #324). Persisting that value cached the outage: every
        later read took the cached-span path, found nothing to mask, and sent the
        segment on. Unlike the request-scoped fixes in ``chat/redactor.py`` and
        the detector layer, the leak then outlived its cause — the detector never
        had to fail again.

        So on a **blocking** failure the file is marked ``pending`` and a full
        re-scan is queued instead. ``pending`` is not a new concept: it is the
        state ``_lazy_dispatch_redaction`` already uses, and every status-aware
        reader honours it (the transcript read withholds, chat's cached path
        refuses and falls back to inline fail-closed masking, ``llm_guard``
        defers). ``failed`` would be wrong — ``llm_guard`` turns it into a
        NON-retryable refusal, permanently breaking summarization for the file —
        and refusing the edit outright would be worse still: a user fixing a
        typo should not be blocked by a detector outage.

        What *is* persisted is the spans the detectors that DID run found. They
        are real findings and they were detected against the NEW text, so their
        offsets address the text they are stored beside; the previous spans are
        simply gone, because there is no meaningful way to realign them. Same
        disposition ``detect_and_store`` takes on a partial pass: keep the
        findings, let the status say the result is incomplete.

        Blocking is decided against the **file owner's** effective policy — the
        subject ``llm_guard.resolve_llm_masking`` uses, because the content is
        theirs. Resolving the *editor's* config would let an admin whose own
        redaction is off cache an unexamined segment as clean in someone else's
        transcript. And it is narrow on purpose
        (:func:`~app.services.redaction.config.blocking_detector_failures`): only
        a detector feeding a category that policy actually masks may withhold, so
        a deployment whose engine serves no PII and that never enabled ``pii`` is
        untouched.

        Args:
            db: The edit's session. Never committed here: the caller commits the edit
                and any stale mark together, then queues a re-scan if one is owed.
            media_file: The edited segment's file (the policy subject).
            segment: The segment whose ``text`` just changed. Its ``redactions``
                and ``toxicity`` are updated in place.

        Returns:
            ``"done"`` when the cached spans can be trusted, ``"stale"`` when the
            file was marked for re-detection and a scan already coming covers it,
            ``"rescan"`` when it was marked and the caller must queue the re-scan
            after its commit (``RedactionService.queue_rescan``).
        """
        from app.services.redaction.config import blocking_detector_failures
        from app.services.redaction.config import resolve_effective_config

        failures: list[str] = []
        try:
            det_cfg = detection_config_for_all()
            det_cfg["language"] = media_file.language
            span_dicts, toxicity = RedactionService.detect_segment_spans(
                str(segment.text),
                segment.words,
                det_cfg,
                failures=failures,
            )
        except Exception:  # edit-time boundary: the segment is marked stale below
            # Not just one detector — the whole re-detection. Nothing was
            # examined, and the segment's cached spans still describe the text it
            # had before the edit.
            logger.warning("Re-detection after a segment edit raised", exc_info=True)
            return RedactionService._mark_redaction_stale(db, media_file, ["*"])

        segment.redactions = span_dicts or None
        segment.toxicity = toxicity

        blocking: list[str] = []
        if failures:
            try:
                cfg = resolve_effective_config(
                    db,
                    int(media_file.user_id),
                    organization_id=getattr(media_file, "organization_id", None),
                )
                blocking = sorted(blocking_detector_failures(failures, cfg.enabled_categories))
            except Exception:
                # Fail CLOSED: an unresolvable policy is not an absent policy. If
                # we cannot tell whether the owner masks these categories, we
                # cannot tell that caching this result is safe.
                logger.exception(
                    "Could not resolve the owner's redaction policy after a segment edit; "
                    "treating every failed detector as blocking"
                )
                blocking = sorted(set(failures))

        if blocking:
            return RedactionService._mark_redaction_stale(db, media_file, blocking)
        if lock_redaction_status(db, media_file) == redaction_defaults.REDACTION_STATUS_PROCESSING:
            # A scan in flight read this segment's OLD text and would overwrite these spans
            # under ``done``. Re-marking ``pending`` makes its terminal write lose, and it
            # re-scans (rescan_coordination.finish_scan).
            media_file.redaction_status = redaction_defaults.REDACTION_STATUS_PENDING
        return "done"

    @staticmethod
    def _mark_redaction_stale(db: Session, media_file: MediaFile, detectors: list[str]) -> str:
        """Mark a file's cached spans stale in the CALLER's transaction.

        Nothing is committed or queued here. The stale mark commits in the same transaction
        as the edit that caused it, so no reader ever sees the new text beside ``done``, and
        the request issues one commit. The re-scan is queued by the caller AFTER that commit
        (``RedactionService.queue_rescan``), so the worker cannot read the pre-edit rows.

        Args:
            db: The edit's session. The file's row stays locked until its commit.
            media_file: File whose cached spans are no longer trustworthy.
            detectors: What could not be trusted, for the operator-facing log.

        Returns:
            ``"rescan"`` when the caller must queue a re-scan after committing, ``"stale"``
            when a scan already queued or running covers this edit. A detector outage never
            raises; a database error does, and fails the edit with nothing committed.
        """
        previous = lock_redaction_status(db, media_file)
        media_file.redaction_status = redaction_defaults.REDACTION_STATUS_PENDING
        logger.warning(
            "A segment edit on file %s could not be examined by detectors %s. The file's "
            "cached spans are marked stale (pending) and a full re-detection follows the "
            "edit's commit, rather than caching an unexamined segment as clean.",
            media_file.id,
            detectors,
        )
        # A scan already coming covers the edit (rescan_coordination), so a run of edits
        # costs one scan, not one per edit.
        return "stale" if previous in SCAN_COMING else "rescan"

    @staticmethod
    def _run_llm_detector(
        db: Session, media: MediaFile, segments: list[TranscriptSegment], failures: list[str]
    ) -> dict[int, list]:
        """Run the owner's LLM detector, returning ``{segment_index: [span dicts]}``.

        ``"llm"`` is appended to ``failures`` when it did not examine the text. Unreadable
        provider settings are not missing ones: the scan returns to pending and the error
        propagates so the task retries, rather than recording a gap that outlives the outage.
        """
        try:
            from app.services.redaction.detectors import llm

            seg_dicts = [{"text": s.text, "words": s.words} for s in segments]
            with llm_usage_run("redaction", file_id=media.id):
                detected = llm.detect_with_llm(seg_dicts, int(media.user_id), failures=failures)
        except SQLAlchemyError:
            RedactionService._return_to_pending(db, media, "LLM provider settings unreadable")
            raise
        except LLMBudgetExceededError as refused:
            # The token limits refused the detector: it did not examine the text, so the scan
            # records the gap exactly like any other detector failure (fail closed).
            logger.warning(
                "LLM redaction detection for file %s refused: %s", media.id, refused.code
            )
            failures.append("llm")
            return {}
        except Exception:  # optional-detector boundary: recorded in `failures`
            logger.warning("LLM redaction detection failed for file %s", media.id, exc_info=True)
            failures.append("llm")
            return {}
        return {idx: [sp.model_dump() for sp in spans] for idx, spans in detected.items()}

    @staticmethod
    def _owner_wants_llm_or_defer(db: Session, media: MediaFile) -> bool:
        """Resolve the LLM-detector choice, returning the scan to pending if unreadable.

        An owner policy that cannot be read is different from one that is unset.
        The scan goes back to pending (not failed: failed is a permanent refusal
        downstream) and the error propagates so the task retries.
        """
        try:
            return RedactionService._owner_wants_llm(
                db, int(media.user_id), organization_id=getattr(media, "organization_id", None)
            )
        except Exception:
            RedactionService._return_to_pending(db, media, "Redaction policy unreadable")
            raise

    @staticmethod
    def _return_to_pending(db: Session, media: MediaFile, why: str) -> None:
        """Put a scan back to pending (not failed: failed is a permanent refusal downstream).

        The rollback is unconditional: after a failed SQL statement ``is_active`` still reads
        True while PostgreSQL has aborted the transaction. Callers run before any detection
        write, so the only earlier write (PROCESSING) is already committed.
        """
        file_id = media.id  # read now: a rollback expires the object
        try:
            db.rollback()
            media.redaction_status = redaction_defaults.REDACTION_STATUS_PENDING
            db.commit()
            logger.warning("%s for file %s; scan left pending", why, file_id)
        except SQLAlchemyError:
            logger.error("Could not return file %s to pending (%s)", file_id, why)

    @staticmethod
    def _owner_wants_llm(db: Session, user_id: int, *, organization_id: int | None = None) -> bool:
        from app.services.redaction.config import resolve_effective_config

        cfg = resolve_effective_config(db, user_id, organization_id=organization_id)
        return "llm" in cfg.detectors

    # --------------------------------------------------------------- read-time mask
    @staticmethod
    def mask_segment(
        text: str,
        cached_spans: list[dict] | None,
        words: list[dict] | None,
        cfg: EffectiveRedactionConfig,
        reveal_categories: set[str] | None = None,
    ) -> tuple[str, list[dict]]:
        """Apply masking to one segment's text. Returns (masked_text, applied_span_dicts)."""
        if not cfg.enabled or not text:
            return text, []

        allowset = {a.strip().lower() for a in cfg.allowlist if a.strip()}
        spans: list = []

        for raw in cached_spans or []:
            cat = raw.get("category")
            # Filter cached PII by the entity types the user/admin actually wants masked.
            if cat == "pii" and raw.get("entity_type") not in cfg.pii_entities:
                continue
            # Allowlist (read-time) — never mask explicitly allowed words.
            covered = text[raw.get("char_start", 0) : raw.get("char_end", 0)].strip().lower()
            if covered and covered in allowset:
                continue
            spans.append(raw)

        # Custom words are per-user → matched at read time.
        if "custom" in cfg.enabled_categories and cfg.custom_words:
            spans.extend(
                s.model_dump()
                for s in wordlist.find_custom_spans(text, cfg.custom_words, words, cfg.allowlist)
            )

        masked, applied = apply_redactions(
            text,
            spans,
            style=cfg.style,
            enabled_categories=cfg.enabled_categories,
            reveal_categories=reveal_categories or set(),
        )
        return masked, [s.model_dump() for s in applied]

    @staticmethod
    def is_segment_toxic(toxicity: dict | None, cfg: EffectiveRedactionConfig) -> bool:
        """Whether a segment should be flagged toxic given the user's threshold."""
        if not toxicity or "toxicity" not in cfg.enabled_categories:
            return False
        return float(toxicity.get("toxic", 0.0)) >= cfg.toxicity_threshold
