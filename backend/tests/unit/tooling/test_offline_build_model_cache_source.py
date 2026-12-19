"""``build-offline-package.sh`` can seed its model cache from an earlier one (pipeline plan I-6).

``OFFLINE_MODEL_CACHE_SOURCE=<dir>`` hard-links the verified files of an earlier cache into the
build's cache so only missing sets download. The seeding only saves downloads: ``download-models.sh``
still pulls anything missing or not matching its pinned hash and ``models verify`` still re-hashes
every set, so nothing seeded is trusted. These tests pin what is and is not carried over, that
nothing already in the cache is overwritten, and that the default (no variable) seeds nothing.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function

BUILDER = REPO_ROOT / "scripts" / "build" / "build-offline-package.sh"


def _make_source(root: Path) -> Path:
    src = root / "src"
    (src / "engine" / "diar").mkdir(parents=True)
    (src / "engine" / "diar" / "model.bin").write_text("weights")
    (src / "engine" / "diar" / "big.bin.partial").write_text("half")
    (src / "engine" / "vad").mkdir()
    (src / "engine" / "vad" / "vad.onnx").write_text("vad")
    (src / "engine" / "licences").mkdir()
    (src / "engine" / "licences" / "accepted.json").write_text("{}")
    (src / "engine" / "tune").mkdir()
    (src / "engine" / "tune" / "speakrs.json").write_text("{}")
    (src / "engine" / "cuda-cache").mkdir()
    (src / "engine" / "cuda-cache" / "k").write_text("k")
    (src / "engine" / "engine-provision.json").write_text("{}")
    (src / "nltk_data" / "tokenizers").mkdir(parents=True)
    (src / "nltk_data" / "tokenizers" / "punkt").write_text("p")
    return src


def _seed(source: Path, cache: Path) -> subprocess.CompletedProcess[str]:
    script = "\n".join(
        [
            'print_info() { echo "INFO $*"; }',
            'print_warning() { echo "WARN $*"; }',
            'print_error() { echo "ERR $*"; }',
            extract_function(BUILDER, "seed_model_cache_from_source"),
            f'seed_model_cache_from_source "{source}" "{cache}"',
        ]
    )
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=60, check=False
    )


def test_verified_files_are_hard_linked_and_host_bound_files_are_not_carried(
    tmp_path: Path,
) -> None:
    src = _make_source(tmp_path)
    cache = tmp_path / "cache"
    done = _seed(src, cache)
    assert done.returncode == 0, done.stdout + done.stderr
    linked = cache / "engine" / "diar" / "model.bin"
    assert linked.read_text() == "weights"
    assert os.path.samefile(linked, src / "engine" / "diar" / "model.bin"), "a link, not a copy"
    assert (cache / "engine" / "vad" / "vad.onnx").exists()
    assert (cache / "nltk_data" / "tokenizers" / "punkt").exists()
    for skipped in ("licences", "tune", "cuda-cache", "engine-provision.json"):
        assert not (cache / "engine" / skipped).exists(), skipped
    assert not (cache / "engine" / "diar" / "big.bin.partial").exists()
    assert (src / "engine" / "diar" / "big.bin.partial").exists(), "the source is not touched"


def test_a_file_the_cache_already_has_is_not_overwritten(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    cache = tmp_path / "cache"
    (cache / "engine" / "diar").mkdir(parents=True)
    (cache / "engine" / "diar" / "model.bin").write_text("newer")
    done = _seed(src, cache)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (cache / "engine" / "diar" / "model.bin").read_text() == "newer"
    assert (src / "engine" / "diar" / "model.bin").read_text() == "weights"


def test_a_source_without_an_engine_folder_is_refused(tmp_path: Path) -> None:
    """Must fire: a mistyped path would otherwise seed nothing and the build would silently
    download everything, the thing this option exists to avoid."""
    (tmp_path / "typo").mkdir()
    done = _seed(tmp_path / "typo", tmp_path / "cache")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "OFFLINE_MODEL_CACHE_SOURCE" in done.stdout


def test_the_source_being_the_cache_itself_is_a_no_op(tmp_path: Path) -> None:
    src = _make_source(tmp_path)
    done = _seed(src, src)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (src / "engine" / "diar" / "big.bin.partial").exists()


def test_download_models_seeds_only_when_the_variable_is_set() -> None:
    body = extract_function(BUILDER, "download_models")
    guard = 'if [ -n "${OFFLINE_MODEL_CACHE_SOURCE:-}" ]; then'
    assert guard in body
    assert body.index(guard) < body.index('bash "$(pwd)/scripts/ops/download-models.sh"'), (
        "seed first, then pull + verify"
    )
