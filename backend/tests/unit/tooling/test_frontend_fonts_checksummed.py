"""The frontend build checks every font it downloads against a recorded sha256 (plan 11, CTR-3).

``frontend/scripts/download-fonts.js`` runs in the image build (``npm run build``'s
``prebuild``) and fetched the Poppins files from fonts.gstatic.com with no check, so whatever
the CDN served shipped in the image. Each entry now carries a sha256; a download that differs
stops the build, and a file on disk that differs is fetched again.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "frontend" / "scripts" / "download-fonts.js"
#: A stand-in for fetch: every URL answers 200 with one byte, which matches no recorded sha256.
_FAKE_FETCH = (
    "data:text/javascript,globalThis.fetch=async()=>"
    "({ok:true,arrayBuffer:async()=>new Uint8Array([120]).buffer})"
)


def test_every_font_carries_a_sha256():
    entries = re.findall(
        r"name: '(\w+)',\s*url: '([^']+)',\s*sha256: '([0-9a-f]*)'", SCRIPT.read_text("utf-8")
    )
    urls = re.findall(r"url: '([^']+)'", SCRIPT.read_text("utf-8"))
    assert len(entries) == len(urls) == 5, entries
    assert all(len(digest) == 64 for _, _, digest in entries), entries


def test_a_download_with_the_wrong_sha256_fails_the_build(tmp_path: Path):
    # node is on the host and in the gate image (backend/Dockerfile.test copies it in).
    assert shutil.which("node"), "node is not on PATH"
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / SCRIPT.name)
    (tmp_path / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    run = subprocess.run(
        ["node", "--import", _FAKE_FETCH, f"scripts/{SCRIPT.name}"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 1, run.stdout + run.stderr
    assert "IntegrityError" in run.stderr and "expected" in run.stderr, run.stderr
    assert not list((tmp_path / "static" / "fonts").glob("*.woff2")), "a bad file was written"
