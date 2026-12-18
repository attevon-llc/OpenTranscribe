"""The punkt_tab downloader: pinned digest, safe unpack, nothing fetched when present.

It needs no NLTK package; the zip is plain data the engine's Punkt port reads. The fetch is a
``file://`` URL to a zip written here, so the real download, hash check and unpack run.
"""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest

from tests.unit.tooling._downloader_package import package_module

pytestmark = pytest.mark.unit


@pytest.fixture
def downloader():
    return package_module("nltk")


def _zip(path: Path, members: dict[str, bytes]) -> tuple[str, str]:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return path.as_uri(), hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    root = tmp_path / "nltk_data"
    monkeypatch.setenv("NLTK_DATA", str(root))
    return root


def test_the_package_is_unpacked_when_its_digest_matches(downloader, data_dir, tmp_path):
    url, digest = _zip(tmp_path / "p.zip", {"punkt_tab/english/ortho_context.tab": b"x"})

    result = downloader.download_nltk_data(url, digest)["nltk"]

    assert result["status"] == "downloaded"
    assert (data_dir / "tokenizers/punkt_tab/english/ortho_context.tab").read_bytes() == b"x"


def test_a_digest_mismatch_installs_nothing(downloader, data_dir, tmp_path):
    url, _ = _zip(tmp_path / "p.zip", {"punkt_tab/english/ortho_context.tab": b"x"})

    result = downloader.download_nltk_data(url, "0" * 64)["nltk"]

    assert result["status"] == "failed"
    assert "sha256" in result["error"]
    assert not (data_dir / "tokenizers").exists()


def test_a_member_outside_the_data_directory_is_refused(downloader, data_dir, tmp_path):
    url, digest = _zip(tmp_path / "p.zip", {"../escape.txt": b"x"})

    result = downloader.download_nltk_data(url, digest)["nltk"]

    assert result["status"] == "failed"
    assert not (data_dir / "escape.txt").exists()


def test_a_present_package_is_not_fetched_again(downloader, data_dir):
    marker = data_dir / downloader.PUNKT_TAB_MARKER
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b"x")

    result = downloader.download_nltk_data("https://invalid.example/never-fetched.zip")["nltk"]

    assert result["status"] == "present"


def test_only_https_and_file_urls_are_fetched(downloader, data_dir):
    result = downloader.download_nltk_data("ftp://example.invalid/p.zip", "0" * 64)["nltk"]

    assert result["status"] == "failed"
    assert "only https and file" in result["error"]
