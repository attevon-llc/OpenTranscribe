"""v0.7.0's PII results, replayed through the engine path, cache the spans v0.7.0 cached.

The engine's Presidio port returns v0.7.0's analyzer rows exactly (the PII-300 goldens,
``engine/crates/ot-pii/tests/fixtures/golden_pii300.json``, recorded from v0.7.0's analyzer by
the parity oracle and matched span-for-span by ``ot-pii``'s own tests). This module checks the
other half: fed those rows, the app's side (the engine client, ``pii_engine``'s chunking,
``_ENTITY_MAP``, the ``pii_entities`` / ``pii_confidence`` filters and ``detect_and_store``'s
write) caches exactly the spans v0.7.0's ``pii_presidio._spans_from_raw`` produced. Together they
show the PII half of a re-scan writes what the cache holds; the version still moved to ``v2``
for the GLiNER and toxicity score tolerances (see ``redaction_defaults.REDACTION_MODEL_VERSION``).

The expected spans are computed here from the goldens with v0.7.0's mapping and filters,
written out independently of the app code (``_V070_ENTITY_MAP`` below, frozen), so a change to
the app's table or filters fails this test. Red: drop an ``_ENTITY_MAP`` entry, or the map.
"""

from __future__ import annotations

import json
import uuid as uuid_pkg
from pathlib import Path

import pytest

from app.core import redaction_defaults
from tests.fixtures.fake_text_engine import FakeTextEngine
from tests.fixtures.fake_text_engine import install_fake_text_engine

GOLDEN = (
    Path(__file__).resolve().parents[3] / "engine/crates/ot-pii/tests/fixtures/golden_pii300.json"
)

#: v0.7.0's ``pii_presidio._ENTITY_MAP``, frozen as the oracle (never import the app's).
_V070_ENTITY_MAP = {
    "PERSON": "NAME",
    "EMAIL_ADDRESS": "EMAIL",
    "PHONE_NUMBER": "PHONE",
    "US_SSN": "SSN",
    "CREDIT_CARD": "CREDIT_CARD",
    "IBAN_CODE": "IBAN",
    "IP_ADDRESS": "IP_ADDRESS",
    "US_BANK_NUMBER": "BANK_ACCOUNT",
    "LOCATION": "LOCATION",
    "GPE": "LOCATION",
    "ADDRESS": "ADDRESS",
    "ORGANIZATION": "ORGANIZATION",
    "ORG": "ORGANIZATION",
    "NRP": "NAME",
}
#: v0.7.0's detection config: every app entity, confidence floor 0.4.
_V070_MIN_SCORE = 0.4


@pytest.fixture(scope="module")
def golden() -> list[dict]:
    rows: list[dict] = json.loads(GOLDEN.read_text())
    assert len(rows) == 300, "the PII-300 golden set changed size"
    return rows


def _expected(entry: dict) -> list[tuple[int, int, str, float]]:
    out = []
    for entity, start, end, score, *_rest in entry["results"]:
        label = _V070_ENTITY_MAP.get(entity)
        if label is None or label not in redaction_defaults.REDACTION_PII_ENTITIES:
            continue
        if score < _V070_MIN_SCORE:
            continue
        out.append((start, end, label, float(score)))
    return sorted(out)


def test_detect_and_store_caches_v070s_spans_for_the_pii300_goldens(
    db_session, normal_user, monkeypatch, golden
):
    from app.core.enums import FileStatus
    from app.models.media import MediaFile
    from app.models.transcript_segment import TranscriptSegment
    from app.services.redaction.service import RedactionService

    by_text = {entry["text"]: entry["results"] for entry in golden}
    engine = install_fake_text_engine(
        monkeypatch,
        FakeTextEngine(analyzer=lambda text: [tuple(r[:4]) for r in by_text[text]]),
    )

    media = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=normal_user.id,
        filename=f"pii-parity-{uuid_pkg.uuid4().hex[:8]}.wav",
        storage_path=f"pii-parity/{uuid_pkg.uuid4().hex}",
        file_size=1,
        content_type="audio/wav",
        language="en",
        status=FileStatus.COMPLETED,
    )
    db_session.add(media)
    db_session.flush()
    segments = []
    for idx, entry in enumerate(golden):
        segment = TranscriptSegment(
            uuid=uuid_pkg.uuid4(),
            media_file_id=media.id,
            start_time=float(idx),
            end_time=float(idx) + 1.0,
            text=entry["text"],
        )
        db_session.add(segment)
        segments.append(segment)
    db_session.flush()

    result = RedactionService.detect_and_store(db_session, media.id)

    assert result["status"] == "done", result
    assert "pii" in result["detectors"]
    assert engine.pii_texts == [entry["text"] for entry in golden], "one text per segment"
    mismatched = []
    expected_total = 0
    for segment, entry in zip(segments, golden, strict=True):
        db_session.refresh(segment)
        want = _expected(entry)
        expected_total += len(want)
        got = sorted(
            (s["char_start"], s["char_end"], s["entity_type"], s["confidence"])
            for s in segment.redactions or []
            if s["category"] == "pii"
        )
        if got != want:
            mismatched.append((entry["id"], want, got))
    assert expected_total > 500, "the goldens must carry real PII for this to prove anything"
    assert not mismatched, f"{len(mismatched)} segments differ from v0.7.0, first: {mismatched[0]}"
