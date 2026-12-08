"""The live archive key layout, pinned to the golden file the Rust engine also tests against."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.pipeline_constants import SAMPLE_RATE
from app.services.live import archive_keys

_GOLDEN = json.loads(
    (
        Path(__file__).resolve().parents[3]
        / "engine/crates/ot-engine-live/tests/fixtures/archive_keys_golden.json"
    ).read_text()
)
_CASES = [(c["file_uuid"], c["first_sample"], c["key"]) for c in _GOLDEN["cases"]]


def test_golden_constants_match() -> None:
    assert _GOLDEN["parts_root"] == archive_keys.PARTS_ROOT
    assert _GOLDEN["archive_root"] == archive_keys.ARCHIVE_ROOT
    assert _GOLDEN["segment_extension"] == archive_keys.SEGMENT_EXTENSION
    assert _GOLDEN["sample_rate"] == SAMPLE_RATE
    assert _GOLDEN["digits"] == archive_keys.SEGMENT_DIGITS


@pytest.mark.parametrize(("file_uuid", "first_sample", "key"), _CASES)
def test_segment_key_round_trips(file_uuid: str, first_sample: int, key: str) -> None:
    assert archive_keys.segment_key(file_uuid, first_sample) == key
    assert archive_keys.parse_segment_key(key) == (file_uuid, first_sample)


def test_prefixes_match_golden() -> None:
    p = _GOLDEN["prefixes"]
    assert archive_keys.parts_prefix(p["file_uuid"]) == p["parts"]
    assert archive_keys.archive_prefix(p["file_uuid"]) == p["archive"]
    assert archive_keys.archive_key(p["file_uuid"]) == p["archive_key"]
    assert archive_keys.wav_archive_key(p["file_uuid"]) == p["wav_archive_key"]
    assert archive_keys.work_key(p["file_uuid"]) == p["work_key"]
    assert archive_keys.is_archive_key(p["file_uuid"], p["archive_key"])
    assert archive_keys.is_archive_key(p["file_uuid"], p["wav_archive_key"])
    assert not archive_keys.is_archive_key(p["file_uuid"], p["work_key"])
    assert archive_keys.archive_prefixes(p["file_uuid"]) == (p["parts"], p["archive"])


@pytest.mark.parametrize("key", _GOLDEN["unparseable"])
def test_foreign_keys_do_not_parse(key: str) -> None:
    assert archive_keys.parse_segment_key(key) is None


def test_lexical_order_is_time_order() -> None:
    uuid = _GOLDEN["prefixes"]["file_uuid"]
    samples = [0, 9, 10, 160_000, 1_600_000, 999_999_999_999]
    keys = [archive_keys.segment_key(uuid, s) for s in samples]
    assert keys == sorted(keys)


@pytest.mark.parametrize("bad", [-1, 10**12])
def test_segment_key_refuses_out_of_range(bad: int) -> None:
    with pytest.raises(ValueError):
        archive_keys.segment_key("0b2c7d1e-5f3a-4c8b-9d2e-1a6f4b8c3e57", bad)
