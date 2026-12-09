"""The export archive writer: a valid streamed ZIP, hashed as written, capped, never truncated (#796)."""

from __future__ import annotations

import hashlib
import secrets
import zipfile
from pathlib import Path

import pytest

from app.services.privacy.export.writer import ArchiveWriter
from app.services.privacy.export.writer import ExportTooLargeError

pytestmark = pytest.mark.unit


def test_the_archive_is_a_valid_zip_and_its_digest_and_size_are_those_of_the_file(tmp_path: Path):
    path = tmp_path / "a.zip"
    with ArchiveWriter(path) as writer:
        writer.add_text("one.json", '{"a": 1}')
        writer.add_text("dir/two.json", "x" * 200_000)
    assert writer.result is not None

    data = path.read_bytes()
    assert writer.result.size_bytes == len(data)
    assert writer.result.sha256 == hashlib.sha256(data).hexdigest()
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        assert archive.read("one.json") == b'{"a": 1}'
        assert len(archive.read("dir/two.json")) == 200_000


def test_an_archive_past_the_cap_fails_and_has_no_result(tmp_path: Path):
    path = tmp_path / "big.zip"
    with pytest.raises(ExportTooLargeError), ArchiveWriter(path, max_bytes=2_000) as writer:
        writer.add_text("a.json", secrets.token_hex(20_000))
    assert writer.result is None


def test_the_cap_is_on_the_bytes_that_would_be_uploaded_not_the_member_count(tmp_path: Path):
    path = tmp_path / "ok.zip"
    with ArchiveWriter(path, max_bytes=50_000) as writer:
        for number in range(20):
            writer.add_text(f"m{number}.json", "{}")
    assert writer.result is not None
    assert writer.result.size_bytes <= 50_000
    assert writer.members == 20


def test_a_member_name_used_twice_is_refused(tmp_path: Path):
    with pytest.raises(ValueError, match="duplicate"), ArchiveWriter(tmp_path / "d.zip") as writer:
        writer.add_text("a.json", "1")
        writer.add_text("a.json", "2")


def test_an_error_inside_the_archive_leaves_no_result(tmp_path: Path):
    with pytest.raises(RuntimeError), ArchiveWriter(tmp_path / "e.zip") as writer:
        writer.add_text("a.json", "1")
        raise RuntimeError("boom")
    assert writer.result is None


def test_lines_are_streamed_one_document_per_line(tmp_path: Path):
    from app.services.privacy.export.archive_schema import TagOut

    path = tmp_path / "l.zip"
    with ArchiveWriter(path) as writer:
        count = writer.add_lines("tags.jsonl", (TagOut(name=f"t{i}") for i in range(3)))
    assert count == 3
    with zipfile.ZipFile(path) as archive:
        lines = archive.read("tags.jsonl").decode().splitlines()
    assert [TagOut.model_validate_json(line).name for line in lines] == ["t0", "t1", "t2"]
