"""The rehearsal's `compare` must fail on each planted regression (gate GE, Wave E plan 14)."""

from __future__ import annotations

import copy
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO / "scripts" / "bench"))

from voiceprint_upgrade_rehearsal import compare

_WRAPPER = _REPO / "scripts" / "bench" / "voiceprint-upgrade-rehearsal.sh"


def _speaker(uuid: str, name: str | None, source: str | None, profile: str | None) -> dict:
    return {
        "uuid": uuid,
        "display_name": name,
        "profile_uuid": profile,
        "identity_source": source,
        "suggested_name": None,
    }


def _before() -> dict:
    return {
        "speakers": [
            _speaker("s1", "Alice", "human", "p1"),
            _speaker("s2", "Bob", None, "p2"),
            _speaker("s3", "Carol", "voiceprint", "p1"),
            _speaker("s4", None, None, None),
        ],
        "review_speaker_uuids": [],
        "review_count": 0,
        "run": None,
        "item_status_counts": {},
        "skipped_by_reason": {},
        "indices": ["speakers_v4"],
        "alias_targets": ["speakers_v4"],
        "v5": {"speaker_uuids": [], "duplicate_count": 0, "dims": []},
    }


def _after() -> dict:
    snap = copy.deepcopy(_before())
    snap.update(
        run={"state": "complete", "legacy_kind": "v4"},
        item_status_counts={"done": 3, "skipped_media_missing": 1},
        skipped_by_reason={"media_missing": 1},
        csv_row_counts={"skipped": 1, "review": 0},
        indices=["speakers_v5"],
        alias_targets=["speakers_v5"],
        v5={"speaker_uuids": ["s1", "s2", "s3"], "duplicate_count": 0, "dims": [256]},
        v5_write_guard_rejects=0,
    )
    return snap


def _codes(failures: list[compare.Failure]) -> set[str]:
    return {f.code for f in failures}


def test_clean_upgrade_passes() -> None:
    assert compare.compare(_before(), _after(), scenario="upgrade") == []


def test_renamed_human_speaker_fails() -> None:
    after = _after()
    after["speakers"][0]["display_name"] = "Alicia"
    assert "GE-2" in _codes(compare.compare(_before(), after, scenario="upgrade"))


def test_unset_profile_link_of_unlabelled_null_source_fails() -> None:
    # identity_source NULL with a profile reads as human (Wave E plan 1.2)
    after = _after()
    after["speakers"][1]["profile_uuid"] = None
    assert "GE-2" in _codes(compare.compare(_before(), after, scenario="upgrade"))


def test_machine_identity_change_without_review_fails() -> None:
    after = _after()
    after["speakers"][2]["display_name"] = "Dave"
    assert "GE-3" in _codes(compare.compare(_before(), after, scenario="upgrade"))


def test_machine_identity_change_with_review_row_is_allowed() -> None:
    after = _after()
    after["speakers"][2]["display_name"] = "Dave"
    after["review_speaker_uuids"] = ["s3"]
    assert "GE-3" not in _codes(compare.compare(_before(), after, scenario="upgrade"))


def test_leftover_legacy_index_fails() -> None:
    after = _after()
    after["indices"] = ["speakers_v4", "speakers_v5"]
    assert "GE-12" in _codes(compare.compare(_before(), after, scenario="upgrade"))


def test_alias_not_on_v5_fails() -> None:
    after = _after()
    after["alias_targets"] = ["speakers_v4"]
    assert "GE-12" in _codes(compare.compare(_before(), after, scenario="upgrade"))


def test_run_not_complete_fails() -> None:
    after = _after()
    after["run"]["state"] = "paused"
    assert "GE-RUN" in _codes(compare.compare(_before(), after, scenario="upgrade"))


def test_pending_item_after_complete_fails() -> None:
    after = _after()
    after["item_status_counts"]["pending"] = 1
    assert "GE-6" in _codes(compare.compare(_before(), after, scenario="upgrade"))


def test_lost_item_against_uninterrupted_reference_fails() -> None:
    reference = _after()
    after = _after()
    after["item_status_counts"]["done"] = 2
    after["v5"]["speaker_uuids"] = ["s1", "s2"]
    failures = compare.compare(_before(), after, scenario="upgrade", reference=reference)
    assert "GE-6" in _codes(failures)


def test_duplicate_v5_document_fails() -> None:
    after = _after()
    after["v5"]["duplicate_count"] = 1
    assert "GE-6" in _codes(compare.compare(_before(), after, scenario="upgrade"))


def test_skipped_csv_count_mismatch_fails() -> None:
    after = _after()
    after["csv_row_counts"]["skipped"] = 0
    assert "GE-5" in _codes(compare.compare(_before(), after, scenario="upgrade"))


def test_v3_vector_in_v5_fails() -> None:
    after = _after()
    after["v5"]["dims"] = [256, 512]
    assert "GE-10" in _codes(compare.compare(_before(), after, scenario="upgrade-v3"))


def test_resurrected_erased_voiceprint_fails() -> None:
    after = _after()
    after["erased_speaker_uuids"] = ["s2"]
    after["purge_residual"] = 0
    assert "GE-9" in _codes(compare.compare(_before(), after, scenario="upgrade"))


def test_empty_install_must_have_no_run_and_only_v5() -> None:
    clean = {
        "speakers": [],
        "review_speaker_uuids": [],
        "review_count": 0,
        "run": None,
        "item_status_counts": {},
        "skipped_by_reason": {},
        "indices": ["speakers_v5"],
        "alias_targets": ["speakers_v5"],
        "v5": {"speaker_uuids": [], "duplicate_count": 0, "dims": []},
    }
    assert compare.compare(None, clean, scenario="empty-install") == []
    dirty = copy.deepcopy(clean)
    dirty["run"] = {"state": "running", "legacy_kind": "v4"}
    assert "GE-1" in _codes(compare.compare(None, dirty, scenario="empty-install"))


@pytest.mark.parametrize(
    "sub",
    [
        "seed-copy",
        "seed-corpus",
        "upgrade",
        "make-v3",
        "snapshot",
        "measure",
        "force-stop",
        "compare",
    ],
)
def test_help_works_for_every_subcommand(sub: str) -> None:
    out = subprocess.run(
        [str(_WRAPPER), sub, "--help"], capture_output=True, text=True, timeout=60, check=False
    )
    assert out.returncode == 0, out.stderr
    assert "usage" in out.stdout.lower()


def test_dry_run_prints_commands_and_runs_nothing() -> None:
    out = subprocess.run(
        [str(_WRAPPER), "force-stop", "--fresh", "ge-r4", "--dry-run"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    assert "restart-backend --fresh ge-r4 --only celery-cpu-worker" in out.stdout
    assert "kill" not in out.stdout.lower()


def test_helpers_are_deterministic_and_correct(tmp_path: Path) -> None:
    from voiceprint_upgrade_rehearsal import inline_cosine
    from voiceprint_upgrade_rehearsal import ops
    from voiceprint_upgrade_rehearsal import seeding

    v = seeding.synthetic_vector("a:1")
    assert len(v) == 512 and abs(sum(x * x for x in v) - 1.0) < 1e-9
    assert v == seeding.synthetic_vector("a:1") != seeding.synthetic_vector("a:2")
    assert seeding.human_subset(["c", "a", "b", "d"]) == ["a", "d"]

    manifest = tmp_path / "m.tsv"
    manifest.write_text(
        "dataset\tmeeting_id\tduration_s\nami\ta1\t3600\nicsi\ti1\t3600\nami\ta2\t3600\n"
    )
    assert [m["meeting_id"] for m in seeding.pick_meetings(manifest, 2.0)] == ["a1", "i1"]

    stored = {"s1": [[0.0, 10.0]], "s2": [[10.0, 20.0]]}
    assert inline_cosine.map_labels(stored, {"X": [[11.0, 19.0]], "Y": [[1.0, 9.0]]}) == {
        "X": "s2",
        "Y": "s1",
    }
    assert inline_cosine.cosine([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert inline_cosine.percentile([1.0, 2.0, 3.0, 4.0], 50) == 2.0

    assert ops.probe_verdict([10.0, 10.0, 10.0], [10.9, 11.0, 10.5])["pass"]
    assert not ops.probe_verdict([10.0, 10.0, 10.0], [11.5, 11.6, 11.7])["pass"]
