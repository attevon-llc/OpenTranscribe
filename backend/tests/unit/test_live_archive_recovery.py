"""Completing or aborting the multipart archive of a live session whose engine died (issue #69).

No storage service: the module's calls into ``multipart_upload`` and the stat are recorders, so
what is asserted is which upload is completed with which parts, and which is aborted.
"""

from __future__ import annotations

import pytest

from app.core.exceptions import StorageUnavailableError
from app.services.live import archive_recovery as ar
from app.services.live.archive_keys import archive_key
from app.services.live.archive_keys import archive_prefix
from app.services.live.archive_keys import wav_archive_key

pytestmark = pytest.mark.unit

KEY = "live/f/audio.wav"


def _part(number: int) -> dict[str, object]:
    return {"part_number": number, "etag": f"e{number}", "size": 5 * 1024 * 1024}


class _Store:
    """The bucket as ``archive_recovery`` sees it."""

    def __init__(self, uploads: dict[str, list[dict[str, object]]], size: int | None) -> None:
        self.uploads = uploads
        self.size = size
        self.completed: list[tuple[str, list[int]]] = []
        self.aborted: list[str] = []

    def _abort(self, key: str, upload_id: str) -> bool:
        self.aborted.append(upload_id)
        return True

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        mp = ar.multipart_upload
        monkeypatch.setattr(mp, "incomplete_upload_ids", lambda key: list(self.uploads))
        monkeypatch.setattr(mp, "list_uploaded_parts", lambda key, uid: self.uploads[uid])
        monkeypatch.setattr(
            mp,
            "complete_upload",
            lambda key, uid, parts: self.completed.append((uid, [p["part_number"] for p in parts])),
        )
        monkeypatch.setattr(mp, "abort_upload", self._abort)
        monkeypatch.setattr(ar, "object_exists_and_size", lambda key: self.size)


def test_an_unfinished_upload_with_parts_is_completed_and_reported(monkeypatch) -> None:
    store = _Store({"u1": [_part(1), _part(2)]}, size=10_485_900)
    store.install(monkeypatch)
    assert ar.complete_or_abort(KEY) == ar.RecoveredArchive(KEY, 10_485_900)
    assert store.completed == [("u1", [1, 2])]
    assert store.aborted == []


def test_parts_after_a_gap_are_left_out_so_the_audio_has_no_hole(monkeypatch) -> None:
    store = _Store({"u1": [_part(1), _part(2), _part(4)]}, size=1)
    store.install(monkeypatch)
    ar.complete_or_abort(KEY)
    assert store.completed == [("u1", [1, 2])]


def test_an_upload_with_no_parts_is_aborted_and_nothing_is_reported(monkeypatch) -> None:
    store = _Store({"u1": []}, size=None)
    store.install(monkeypatch)
    assert ar.complete_or_abort(KEY) == ar.NO_ARCHIVE
    assert store.aborted == ["u1"]
    assert store.completed == []


def test_a_second_unfinished_upload_of_the_key_is_aborted_not_completed(monkeypatch) -> None:
    store = _Store({"u1": [_part(1)], "u2": [_part(1)]}, size=5)
    store.install(monkeypatch)
    ar.complete_or_abort(KEY)
    assert store.completed == [("u1", [1])]
    assert store.aborted == ["u2"]


def test_an_object_the_engine_already_completed_is_reported_as_it_is(monkeypatch) -> None:
    store = _Store({}, size=777)
    store.install(monkeypatch)
    assert ar.complete_or_abort(KEY) == ar.RecoveredArchive(KEY, 777)
    assert store.completed == [] and store.aborted == []


def test_the_key_is_the_one_the_engine_writes() -> None:
    assert archive_key("abc") == "live/abc/audio.flac"
    assert wav_archive_key("abc") == "live/abc/audio.wav"
    assert archive_prefix("abc") == "live/abc/"


class _Discards:
    def __init__(self, monkeypatch, *, fail_parts: bool = False) -> None:
        self.calls: list[str] = []

        def delete_prefix(prefix: str) -> None:
            self.calls.append(f"prefix:{prefix}")
            if fail_parts:
                raise StorageUnavailableError("down")

        monkeypatch.setattr(ar, "delete_prefix", delete_prefix)
        monkeypatch.setattr(ar, "delete_file", lambda key: self.calls.append(f"file:{key}"))
        monkeypatch.setattr(
            ar.multipart_upload,
            "abort_uploads_for_object",
            lambda key: self.calls.append(f"abort:{key}"),
        )


def test_discarding_the_engine_archive_removes_the_parts_and_the_assembled_object(
    monkeypatch,
) -> None:
    rec = _Discards(monkeypatch)
    ar.discard_engine_archive("abc")
    assert rec.calls == [
        "prefix:live-parts/abc/",
        "abort:live/abc/audio.flac",
        "file:live/abc/audio.flac",
        "abort:live/abc/audio.wav",
        "file:live/abc/audio.wav",
    ]


def test_a_failure_removing_the_parts_does_not_stop_the_rest_of_the_discard(monkeypatch) -> None:
    rec = _Discards(monkeypatch, fail_parts=True)
    ar.discard_engine_archive("abc")
    assert "file:live/abc/audio.flac" in rec.calls and "file:live/abc/audio.wav" in rec.calls
