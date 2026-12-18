"""Assembling a live session's segments into one lossless recording (issue #69).

No storage and no database: the bucket is a fake minio client that lists the parts and captures
the stream ``put_object`` is handed, so what is asserted is the bytes that would be uploaded.
The WAV the parts become is the work file the engine encodes to FLAC; the encoder is a seam.
"""

from __future__ import annotations

import hashlib
import io
import struct
import wave
from types import SimpleNamespace

import pytest

from app.services.live import archive_assembly as aa
from app.services.live.archive_keys import archive_key
from app.services.live.archive_keys import parts_prefix
from app.services.live.archive_keys import segment_key
from app.services.live.archive_keys import work_key

pytestmark = pytest.mark.unit

FILE = "0b2c9f64-8a5d-4f0e-9a41-6f1b2f3c4d5e"
FLAC_SIZE = 4321


def _pcm(n_samples: int, fill: int) -> bytes:
    return struct.pack("<h", fill) * n_samples


class _Store:
    """The bucket as ``archive_assembly`` sees it."""

    def __init__(self, parts: dict[int, bytes], assembled: int | None = None) -> None:
        self.parts = parts
        self.assembled = assembled  # size of the FLAC recording already in the bucket
        self.encoded: list[tuple[str, str]] = []
        self.junk: list[str] = []
        self.put: tuple[str, bytes, dict[str, object]] | None = None
        self.read_chunks: list[int] = []

    def list_objects(self, bucket, prefix, recursive):
        assert prefix == parts_prefix(FILE) and recursive
        for first, body in self.parts.items():
            yield SimpleNamespace(object_name=segment_key(FILE, first), size=len(body))
        for key in self.junk:
            yield SimpleNamespace(object_name=key, size=3)

    def uploaded(self) -> tuple[str, bytes, dict[str, object]]:
        assert self.put is not None
        return self.put

    def put_object(self, bucket, key, data, **kw):
        body = bytearray()
        while chunk := data.read(kw["part_size"]):
            assert isinstance(chunk, bytes) and len(chunk) <= kw["part_size"]
            body += chunk
        self.put = (key, bytes(body), kw)

    def encode(self, wav_key: str, flac_key: str) -> int:
        self.encoded.append((wav_key, flac_key))
        self.assembled = FLAC_SIZE
        return FLAC_SIZE

    def open_stream(self, key, *, chunk_bytes):
        first = int(key.rsplit("/", 1)[1].split(".")[0])
        body = self.parts[first]
        for i in range(0, len(body), 7):  # awkward pieces: the layout must not depend on them
            yield body[i : i + 7]

    def install(self, monkeypatch: pytest.MonkeyPatch) -> _Store:
        monkeypatch.setattr(aa, "minio_client", self)
        monkeypatch.setattr(aa, "open_object_stream", self.open_stream)
        monkeypatch.setattr(
            aa,
            "object_exists_and_size",
            lambda k: None if self.assembled is None else self.assembled,
        )
        return self


def _seg(first: int, samples: int) -> aa.Segment:
    return aa.Segment(first, f"k{first}", samples * 2)


def test_the_header_carries_the_true_lengths_and_parses_as_a_wav() -> None:
    header = aa.wav_header(6)
    assert len(header) == aa.WAV_HEADER_BYTES
    with wave.open(io.BytesIO(header + _pcm(3, 1)), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (
            1,
            2,
            16000,
            3,
        )
    assert struct.unpack_from("<I", header, 4)[0] == 6 + 36
    assert struct.unpack_from("<I", header, 40)[0] == 6


def test_a_hole_becomes_silence_of_the_exact_length() -> None:
    layout = aa.plan([_seg(0, 4), _seg(10, 2)])
    assert [(s.first_sample, s.samples, s.segment is None) for s in layout.steps] == [
        (0, 4, False),
        (4, 6, True),
        (10, 2, False),
    ]
    assert layout.total_samples == 12 and layout.holes == ((4, 6),)


def test_a_leading_hole_and_a_short_tail_are_silence_up_to_the_reported_length() -> None:
    layout = aa.plan([_seg(5, 3)], total_samples=20)
    assert layout.holes == ((0, 5), (8, 12))
    assert layout.total_samples == 20


def test_overlapping_segments_are_refused_not_guessed() -> None:
    with pytest.raises(aa.AssemblyError, match="overlaps"):
        aa.plan([_seg(0, 10), _seg(5, 10)])


def test_no_audio_is_not_an_assembly() -> None:
    with pytest.raises(aa.NothingToAssembleError):
        aa.plan([])
    with pytest.raises(aa.NothingToAssembleError):
        aa.plan([_seg(0, 0)], total_samples=100)


def test_a_recording_longer_than_a_wav_can_hold_is_refused() -> None:
    with pytest.raises(aa.AssemblyError, match="WAV"):
        aa.plan([_seg(0, 4)], total_samples=2**31)


def test_the_streamed_body_is_header_then_segments_then_silence(monkeypatch) -> None:
    first, third = _pcm(8, 3), _pcm(5, 9)
    store = _Store({0: first, 12: third}).install(monkeypatch)
    expected = aa.EngineReport(
        total_samples=20,
        segments=2,
        pcm_sha256=hashlib.sha256(first + bytes(8) + third + bytes(6)).hexdigest(),
        holes=((8, 4), (17, 3)),
        complete=False,
    )
    result = aa.assemble(FILE, expected, encode=store.encode)
    key, body, kw = store.uploaded()
    assert key == work_key(FILE) and kw["length"] == -1 and kw["part_size"] == aa.PART_SIZE
    assert kw["content_type"] == "audio/wav"
    assert body == aa.wav_header(40) + first + bytes(8) + third + bytes(6)
    # The recording is the FLAC the engine made of that work file, not the work file.
    assert store.encoded == [(work_key(FILE), archive_key(FILE))]
    assert (result.object_key, result.size_bytes, result.total_samples) == (
        archive_key(FILE),
        FLAC_SIZE,
        20,
    )
    assert result.holes == ((8, 4), (17, 3))
    assert result.pcm_sha256 == expected.pcm_sha256


def test_a_matching_hash_with_no_hole_is_complete(monkeypatch) -> None:
    body = _pcm(6, 2) + _pcm(6, 4)
    store = _Store({0: _pcm(6, 2), 6: _pcm(6, 4)}).install(monkeypatch)
    ok = aa.EngineReport(12, 2, hashlib.sha256(body).hexdigest(), (), True)
    assert aa.assemble(FILE, ok, encode=store.encode).complete is True


def test_a_hash_mismatch_keeps_the_audio_and_is_not_complete(monkeypatch, caplog) -> None:
    store = _Store({0: _pcm(6, 2)}).install(monkeypatch)
    bad = aa.EngineReport(6, 1, "0" * 64, (), True)
    result = aa.assemble(FILE, bad, encode=store.encode)
    assert result.complete is False and store.put is not None
    assert "does not match" in caplog.text


def test_a_hole_is_never_complete_even_when_the_hash_matches(monkeypatch) -> None:
    body = _pcm(2, 1) + bytes(4) + _pcm(2, 1)
    store = _Store({0: _pcm(2, 1), 4: _pcm(2, 1)}).install(monkeypatch)
    report = aa.EngineReport(6, 2, hashlib.sha256(body).hexdigest(), ((2, 2),), True)
    assert aa.assemble(FILE, report, encode=store.encode).complete is False


def test_after_a_crash_there_is_no_report_and_the_recording_ends_at_the_last_segment(
    monkeypatch,
) -> None:
    store = _Store({0: _pcm(4, 1), 4: _pcm(4, 2)}).install(monkeypatch)
    result = aa.assemble(FILE, None, encode=store.encode)
    assert result.total_samples == 8 and result.complete is False
    assert store.uploaded()[1][aa.WAV_HEADER_BYTES :] == _pcm(4, 1) + _pcm(4, 2)


def test_a_key_that_is_not_a_segment_of_this_file_is_skipped(monkeypatch) -> None:
    store = _Store({0: _pcm(2, 1)})
    other = "11111111-1111-4111-8111-111111111111"
    store.junk = [f"live-parts/{FILE}/notes.txt", segment_key(other, 0)]
    store.install(monkeypatch)
    assert [s.first_sample for s in aa.list_segments(FILE)] == [0]


def test_the_work_file_beside_the_parts_is_not_a_segment_and_not_a_warning(
    monkeypatch, caplog
) -> None:
    store = _Store({0: _pcm(2, 1)})
    store.junk = [work_key(FILE)]
    store.install(monkeypatch)
    assert [s.first_sample for s in aa.list_segments(FILE)] == [0]
    assert "Skipping" not in caplog.text


class _Engine:
    """``engine_media.render_audio_export`` and the bucket's ``fput_object``."""

    def __init__(self, flac: bytes, extension: str = "flac") -> None:
        self.flac, self.extension = flac, extension
        self.sources: list[str] = []
        self.formats: list[str] = []
        self.uploaded: tuple[str, bytes, str] | None = None

    def object_source(self, key: str):
        self.sources.append(key)
        return "source"

    def render_audio_export(self, source, out, *, audio_format, audio_stream_index, timeout_s):
        assert source == "source" and timeout_s == aa.RENDER_TIMEOUT_S
        self.formats.append(audio_format)
        out.write(self.flac)
        return SimpleNamespace(
            size=len(self.flac), extension=self.extension, content_type="audio/flac"
        )

    def fput_object(self, bucket, key, path, content_type):
        with open(path, "rb") as f:
            self.uploaded = (key, f.read(), content_type)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> _Engine:
        monkeypatch.setattr(aa.engine_media, "object_source", self.object_source)
        monkeypatch.setattr(aa.engine_media, "render_audio_export", self.render_audio_export)
        monkeypatch.setattr(aa, "minio_client", self)
        return self


def test_the_engine_encodes_the_work_file_and_the_flac_is_stored(monkeypatch) -> None:
    engine = _Engine(b"fLaC-bytes").install(monkeypatch)
    size = aa.encode_flac(work_key(FILE), archive_key(FILE))
    assert size == len(b"fLaC-bytes")
    assert engine.sources == [work_key(FILE)] and engine.formats == ["flac"]
    assert engine.uploaded == (archive_key(FILE), b"fLaC-bytes", "audio/flac")


def test_an_engine_that_answers_with_another_format_is_refused(monkeypatch) -> None:
    engine = _Engine(b"RIFF", extension="wav").install(monkeypatch)
    with pytest.raises(aa.AssemblyError, match="flac"):
        aa.encode_flac(work_key(FILE), archive_key(FILE))
    assert engine.uploaded is None


def test_a_second_run_after_the_parts_were_deleted_reports_the_assembled_object(
    monkeypatch,
) -> None:
    store = _Store({}, assembled=52).install(monkeypatch)
    result = aa.assemble(FILE, aa.EngineReport(4, 1, "x", (), True), encode=store.encode)
    assert (result.object_key, result.size_bytes, result.complete) == (archive_key(FILE), 52, None)
    assert result.total_samples is None
    assert store.put is None and store.encoded == []


def test_nothing_recorded_and_nothing_assembled_is_reported(monkeypatch) -> None:
    _Store({}).install(monkeypatch)
    with pytest.raises(aa.NothingToAssembleError):
        aa.assemble(FILE)


def test_a_segment_shorter_than_listed_fails_the_run(monkeypatch) -> None:
    store = _Store({0: _pcm(4, 1)}).install(monkeypatch)
    real = store.open_stream
    monkeypatch.setattr(
        aa, "open_object_stream", lambda k, chunk_bytes: iter([next(real(k, chunk_bytes=1))])
    )
    with pytest.raises(aa.AssemblyError, match="shorter"):
        aa.assemble(FILE, encode=store.encode)
    assert store.encoded == []


def test_the_parts_are_deleted_only_when_the_assembled_object_is_confirmed(monkeypatch) -> None:
    deleted: list[str] = []
    monkeypatch.setattr(aa, "delete_prefix", deleted.append)
    done = aa.AssembledArchive(archive_key(FILE), 52, "h", 4)
    monkeypatch.setattr(aa, "object_exists_and_size", lambda k: 51)
    with pytest.raises(aa.AssemblyError):
        aa.delete_parts(FILE, done)
    assert deleted == []
    monkeypatch.setattr(aa, "object_exists_and_size", lambda k: 52)
    aa.delete_parts(FILE, done)
    assert deleted == [parts_prefix(FILE)]


def test_the_report_round_trips_through_the_session_row() -> None:
    report = aa.EngineReport(100, 3, "ab", ((10, 5),), False)
    assert aa.EngineReport.from_json(report.as_json()) == report
    assert aa.EngineReport.from_json({"object_key": "live/x/audio.wav"}) is None
    assert aa.EngineReport.from_json(None) is None
