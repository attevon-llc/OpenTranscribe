""" "Could not look" must never read as "found nothing" (issue #324, #403).

The PII detector (then ``pii_presidio``, Presidio in this process) used to swallow its own
failure one level BELOW the ``failures`` sink that every fail-closed masker reads. Measured
on the real detector layer with only the analyzer removed:

    analyzer is None          -> spans=[] failures=[]      blocking={}      PASSES THROUGH
    analyzer.analyze() raises -> spans=[] failures=[]      blocking={}      PASSES THROUGH
    detect_pii() raises       -> spans=[] failures=['pii'] blocking={'pii'} withheld

Only the third reached the sink, and it is the least likely of the three in
production. So a user who had explicitly ENABLED ``pii`` still got chunks posted
to their LLM provider unmasked, silently, while ``mask_chunks`` reported
``was_masked=True``.

The analyzer now runs in the engine (``Text.DetectPii``). These tests drive the real
detector and the real engine client against a fake engine (``fixtures/fake_text_engine``):
no engine registered, an engine that does not serve the role or the GLiNER model, and an
engine whose call fails. The tests that prove the REAL analyzer finds real entities run
against the engine itself (``tests/integration/test_redaction_engine_live.py``); this module
is about the two outcomes that are NOT spans.
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest

from app.core import redaction_defaults
from app.services.redaction.config import blocking_detector_failures
from app.services.redaction.config import detection_config_for_all
from app.services.redaction.detectors import DetectorUnavailableError
from app.services.redaction.detectors import pii_engine
from app.services.redaction.service import RedactionService
from tests.fixtures.fake_text_engine import FakeTextEngine
from tests.fixtures.fake_text_engine import install_fake_text_engine
from tests.fixtures.fake_text_engine import install_no_engine

TEXT = "call me on 555-867-5309 about the invoice"


def _working(text: str) -> list[tuple[str, int, int, float]]:
    """Finds the one phone number in ``TEXT`` and nothing anywhere else."""
    start = text.find("555-867-5309")
    if start < 0:
        return []
    return [("PHONE_NUMBER", start, start + len("555-867-5309"), 0.9)]


def _broken(text: str) -> list[tuple[str, int, int, float]]:
    """A served analyzer whose call fails — a transient fault, not a missing role."""
    raise RuntimeError("nlp engine exploded")


def _working_engine(monkeypatch) -> FakeTextEngine:
    return install_fake_text_engine(monkeypatch, FakeTextEngine(analyzer=_working))


def _broken_engine(monkeypatch) -> FakeTextEngine:
    return install_fake_text_engine(monkeypatch, FakeTextEngine(analyzer=_broken))


# --------------------------------------------------------------------- detector


def test_a_working_analyzer_still_returns_spans(monkeypatch):
    """CONTROL. The raises below must be conditional, not unconditional.

    Without this, a ``detect_pii`` that raised on every call would satisfy every
    other test in this module while detecting nothing at all, forever.
    """
    _working_engine(monkeypatch)

    spans = pii_engine.detect_pii(TEXT, None, detection_config_for_all())

    assert [s.entity_type for s in spans] == ["PHONE"]
    assert TEXT[spans[0].char_start : spans[0].char_end] == "555-867-5309"


def test_an_unbuildable_analyzer_raises_instead_of_returning_no_spans(monkeypatch):
    """Row 1 of the table. Returning ``[]`` here is a clean-looking lie."""
    install_no_engine(monkeypatch)

    with pytest.raises(DetectorUnavailableError):
        pii_engine.detect_pii(TEXT, None, detection_config_for_all())


def test_an_analyze_failure_propagates_rather_than_skipping_the_chunk(monkeypatch):
    """Row 2. A chunk that raised is a chunk nobody examined.

    It must NOT be a ``DetectorUnavailableError``: a built analyzer that threw is
    worth re-running, and that difference is what decides whether
    ``detect_and_store`` marks the file FAILED or merely skipped.
    """
    _broken_engine(monkeypatch)

    with pytest.raises(RuntimeError) as excinfo:
        pii_engine.detect_pii(TEXT, None, detection_config_for_all())

    assert not isinstance(excinfo.value, DetectorUnavailableError)


def test_a_later_chunk_failing_does_not_return_the_earlier_chunks_findings(monkeypatch):
    """Long text is analyzed in 2000-char chunks; a partial pass is not a pass.

    ``continue``-ing past the failing chunk returned the spans found so far and
    reported them as the segment's complete result — the same shape as row 1, one
    frame lower, and invisible to a caller that only sees a span list.
    """
    first_ok = "my number is 555-867-5309. "
    long_text = first_ok + ("filler word " * 400)
    assert len(long_text) > 2000, "text must span more than one analyze() chunk"

    calls: list[int] = []

    def _fails_on_the_second_chunk(text: str) -> list[tuple[str, int, int, float]]:
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("nlp engine exploded on chunk 2")
        start = text.index("555-867-5309")
        return [("PHONE_NUMBER", start, start + len("555-867-5309"), 0.9)]

    install_fake_text_engine(monkeypatch, FakeTextEngine(analyzer=_fails_on_the_second_chunk))

    with pytest.raises(RuntimeError):
        pii_engine.detect_pii(long_text, None, detection_config_for_all())

    assert len(calls) > 1, "the second chunk was never reached — the test proves nothing"


def test_an_unreachable_engine_is_unavailable_not_clean(monkeypatch):
    """An engine that is down could not look: unavailable, never ``[]``."""
    install_fake_text_engine(monkeypatch, FakeTextEngine(analyzer=_working, unreachable=True))

    with pytest.raises(DetectorUnavailableError):
        pii_engine.detect_pii(TEXT, None, detection_config_for_all())


def test_gliner_on_and_not_served_is_unavailable_never_patterns_only(monkeypatch):
    """``pii_use_gliner`` names the span model; an engine without it must not answer.

    A patterns-and-spaCy answer under the GLiNER setting would read as a scan with the name
    model when it had none. The control half proves the same call works once it is served.
    """
    engine = _working_engine(monkeypatch)
    cfg = {**detection_config_for_all(), "pii_use_gliner": True}

    with pytest.raises(DetectorUnavailableError):
        pii_engine.detect_pii(TEXT, None, cfg)
    assert engine.pii_requests == [], "nothing may be sent without the span model"

    engine.models.add(redaction_defaults.REDACTION_PII_GLINER_MODEL)
    spans = pii_engine.detect_pii(TEXT, None, cfg)
    assert [s.entity_type for s in spans] == ["PHONE"]
    ((request, _timeout),) = engine.pii_requests
    assert request.use_ner
    assert request.ner_model_id == redaction_defaults.REDACTION_PII_GLINER_MODEL


# ------------------------------------------------------------------- both sinks


def test_unavailability_reaches_the_failures_sink_every_masker_reads(monkeypatch):
    """The whole point: the sink is what makes a fail-closed masker fail closed."""
    install_no_engine(monkeypatch)

    failures: list[str] = []
    spans, _tox = RedactionService.detect_segment_spans(
        TEXT, None, detection_config_for_all(), run_toxicity=False, failures=failures
    )

    assert spans == []
    assert failures == ["pii"]
    assert blocking_detector_failures(failures, {"pii"}) == {"pii"}


def test_unavailability_is_recorded_in_the_second_sink_and_a_failure_is_not(monkeypatch):
    """``unavailable`` is a strict SUBSET of ``failures``, and only detect_and_store reads it."""
    install_no_engine(monkeypatch)
    failures: list[str] = []
    unavailable: list[str] = []
    RedactionService.detect_segment_spans(
        TEXT,
        None,
        detection_config_for_all(),
        run_toxicity=False,
        failures=failures,
        unavailable=unavailable,
    )
    assert failures == ["pii"]
    assert unavailable == ["pii"]

    _broken_engine(monkeypatch)
    failures = []
    unavailable = []
    RedactionService.detect_segment_spans(
        TEXT,
        None,
        detection_config_for_all(),
        run_toxicity=False,
        failures=failures,
        unavailable=unavailable,
    )
    assert failures == ["pii"], "a broken detector is still a failure"
    assert unavailable == [], "a broken detector is NOT an unavailable one"


# --------------------------------------------------------------- detect_and_store


@pytest.fixture
def seeded_file(db_session, normal_user, monkeypatch):
    """A completed English file with two segments, and no toxicity model loading.

    ``score_texts`` is stubbed because the toxicity weights are a ~500 MB download
    the fast suite must not make; every OTHER detector, the whole failure/skip
    bookkeeping and the status write are the real code under test.
    """
    from app.core.enums import FileStatus
    from app.models.media import MediaFile
    from app.models.transcript_segment import TranscriptSegment
    from app.services.redaction.detectors import toxicity as tox

    monkeypatch.setattr(tox, "score_texts", lambda texts, _lang: [None] * len(texts))

    media = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=normal_user.id,
        filename=f"redaction-{uuid_pkg.uuid4().hex[:8]}.wav",
        storage_path=f"redaction-test/{uuid_pkg.uuid4().hex}",
        file_size=1,
        content_type="audio/wav",
        language="en",
        status=FileStatus.COMPLETED,
    )
    db_session.add(media)
    db_session.flush()
    for idx, text in enumerate((TEXT, "nothing sensitive here at all")):
        db_session.add(
            TranscriptSegment(
                uuid=uuid_pkg.uuid4(),
                media_file_id=media.id,
                start_time=float(idx),
                end_time=float(idx) + 1.0,
                text=text,
            )
        )
    db_session.flush()
    return media


def test_an_absent_pii_role_does_not_flip_the_file_to_failed(db_session, seeded_file, monkeypatch):
    """THE regression that would hurt most users, and the reason this is a skip.

    ``redaction_status = failed`` is not an inert label. ``llm_guard`` turns it
    into a NON-retryable ``RedactionNotReadyError``, which ``defer_for_redaction``
    re-raises immediately — so marking every file FAILED on a deployment whose
    engine simply does not serve PII would permanently break summarization, speaker
    identification and topic extraction for every user with ``redact_before_llm``
    on. Re-running installs nothing, so FAILED ("re-run me") is the wrong word.
    """
    install_no_engine(monkeypatch)

    result = RedactionService.detect_and_store(db_session, seeded_file.id)

    assert result["status"] == "done"
    assert seeded_file.redaction_status == redaction_defaults.REDACTION_STATUS_DONE
    assert "pii" in result["skipped_detectors"], "an unexamined detector must be reported skipped"
    assert "pii" not in result["detectors"], "a detector that never ran must not be reported as ran"


def test_a_failed_pii_call_still_flips_the_file_to_failed(db_session, seeded_file, monkeypatch):
    """The #324 contract survives: a detector that RAN and threw is re-run-worthy.

    Twin of the test above, differing only in which fault is injected — without it,
    "unavailable is a skip" could be read as "PII failures no longer matter".
    """
    _broken_engine(monkeypatch)

    result = RedactionService.detect_and_store(db_session, seeded_file.id)

    assert result["status"] == "failed"
    assert result["detectors"] == ["pii"]
    assert seeded_file.redaction_status == redaction_defaults.REDACTION_STATUS_FAILED


def test_a_healthy_scan_reports_pii_as_run_and_skips_nothing(db_session, seeded_file, monkeypatch):
    """CONTROL for both of the above: neither branch may fire on a working install."""
    _working_engine(monkeypatch)

    result = RedactionService.detect_and_store(db_session, seeded_file.id)

    assert result["status"] == "done"
    assert "pii" in result["detectors"]
    assert result["skipped_detectors"] == []
    assert result["pii_entities_found"] == 1


def test_gliner_not_served_in_a_scan_is_reported_skipped(db_session, seeded_file, monkeypatch):
    """The scan's disposition for the GLiNER case is the unavailable one: done, pii skipped."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "REDACTION_PII_USE_GLINER", True)
    engine = _working_engine(monkeypatch)

    result = RedactionService.detect_and_store(db_session, seeded_file.id)

    assert result["status"] == "done"
    assert "pii" in result["skipped_detectors"]
    assert "pii" not in result["detectors"]
    assert engine.pii_requests == []
