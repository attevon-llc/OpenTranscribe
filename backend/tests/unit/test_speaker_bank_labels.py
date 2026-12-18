"""Speaker bank reference labels (plan A.4.2): derived once from the real reference RTTM."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import labels
from speaker_bank.catalog import Recording
from speaker_bank.errors import BankError

# The first 60 lines of AMI ES2004a's reference RTTM (read-only copy of the real labels).
_RTTM = Path(__file__).resolve().parents[1] / "fixtures" / "speaker_bank" / "ES2004a.head.rttm"
_FULL = Path("/mnt/nas/datasets/speech/ami/references/ES2004a.rttm")


def _recording(dataset="ami", recording_id="ES2004a", **over) -> Recording:
    values = {
        "dataset": dataset,
        "recording_id": recording_id,
        "split": "test",
        "audio_path": Path("/nonexistent.wav"),
        "audio_sha256": "f" * 64,
        "duration_s": 1049.355,
        "reference_rttm": _RTTM,
    }
    values.update(over)
    return Recording(**values)


def test_turn_count_round_trips_and_ids_are_global_ami_ids():
    text = _RTTM.read_text()
    rows = labels.build_labels(_recording(), text)
    assert len(rows) == sum(1 for line in text.splitlines() if line.startswith("SPEAKER")) == 60
    assert {r["participant_id"] for r in rows} == {
        "ami:FEE013",
        "ami:FEE016",
        "ami:MEE014",
        "ami:MEO015",
    }
    assert all(r["participant_global"] for r in rows)
    assert [r["turn_id"] for r in rows][:2] == ["ES2004a:000000", "ES2004a:000001"]


def test_labels_do_not_depend_on_where_the_audio_lives():
    text = _RTTM.read_text()
    first = labels.build_labels(_recording(), text)
    moved = labels.build_labels(_recording(audio_path=Path("/elsewhere/other.wav")), text)
    assert first == moved
    assert (first[0]["ref_speaker"], first[0]["start_s"], first[0]["end_s"]) == (
        "MEO015",
        0.0,
        1.792,
    )


def test_clean_spans_exclude_other_speakers_and_overlap_seconds_add_up():
    rows = labels.build_labels(_recording(), _RTTM.read_text())
    overlapped = [r for r in rows if r["overlap_s"] > 0]
    assert overlapped, "the fixture must contain overlapped speech"
    turns = {t.start: t for t in labels.parse_rttm(_RTTM.read_text())}
    for row in rows:
        span_total = sum(b - a for a, b in row["clean_spans"])
        assert span_total + row["overlap_s"] == pytest.approx(
            row["end_s"] - row["start_s"], abs=2e-3
        )
        for a, b in row["clean_spans"]:
            assert row["start_s"] <= a < b <= row["end_s"]
            for other in turns.values():
                if other.speaker != row["ref_speaker"]:
                    assert min(b, other.end) - max(a, other.start) <= 1e-3


def test_a_speakers_own_overlapping_turns_are_not_overlap():
    rttm = "SPEAKER r 1 0.000 4.000 <NA> <NA> A <NA> <NA>\nSPEAKER r 1 2.000 4.000 <NA> <NA> A <NA> <NA>\n"
    rows = labels.build_labels(_recording("ami", "r"), rttm)
    assert [r["overlap_s"] for r in rows] == [0.0, 0.0]


def test_a_label_with_a_space_stays_one_speaker():
    rttm = "SPEAKER k 1 0.0 2.0 <NA> <NA> Andrej Karpathy <NA> <NA>\n"
    row = labels.build_labels(_recording("karpathy", "k"), rttm)[0]
    assert row["participant_id"] == "karpathy:Andrej Karpathy"


def test_earnings_speakers_are_file_local_and_say_so():
    rttm = "SPEAKER call1 1 0.0 2.0 <NA> <NA> 1 <NA> <NA>\n"
    row = labels.build_labels(_recording("earnings21", "call1"), rttm)[0]
    assert (row["participant_id"], row["participant_global"]) == ("earnings21:call1:1", False)


def test_karpathy_is_marked_acceptance_only():
    row = labels.build_labels(
        _recording("karpathy", "karpathy_full", acceptance_only=True), _RTTM.read_text()
    )[0]
    assert row["acceptance_only"] is True


def test_an_rttm_without_turns_is_an_error():
    with pytest.raises(BankError, match="no SPEAKER lines"):
        labels.build_labels(_recording(), "")


@pytest.mark.skipif(not _FULL.is_file(), reason="needs the read-only speech corpus at /mnt/nas")
def test_the_whole_real_es2004a_reference_round_trips():
    text = _FULL.read_text()
    rows = labels.build_labels(_recording(reference_rttm=_FULL), text)
    assert len(rows) == 260
    assert {r["participant_id"] for r in rows} == {
        "ami:FEE013",
        "ami:FEE016",
        "ami:MEE014",
        "ami:MEO015",
    }
