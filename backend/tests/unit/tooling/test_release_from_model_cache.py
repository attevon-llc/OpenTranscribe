"""The upgrade's shared model cache holds every cache tree the FROM release mounts (D-050, F10).

``mc_prepare_shared_cache`` seeded only ``huggingface``, ``nltk_data`` and ``engine``. A 0.6.x
release also mounts ``torch``, ``sentence-transformers`` and ``opensearch-ml``; its own ``start``
created them empty, so the old workers and OpenSearch downloaded models from the internet, which
breaks the "no internet before publish" rule. The set is now derived from the FROM release's own
compose files and seeded from the live cache: immutable weights hard-linked, every small file a
real copy, so nothing the old release writes in place can reach ``models/``.

These run the real ``lib/model-cache.sh`` against real trees on disk.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_LIB = Path(__file__).resolve().parents[4] / "scripts" / "release-tests" / "lib" / "model-cache.sh"
_STUBS = (
    'gr_log(){ :; }; gr_ok(){ :; }; gr_warn(){ echo "WARN: $*" >&2; }; '
    'gr_die(){ echo "DIE: $*" >&2; exit 1; }; '
)

_FROM_COMPOSE = """services:
  backend:
    volumes:
      - ${MODEL_CACHE_DIR:-./models}/sentence-transformers:/home/appuser/.cache/sentence-transformers
      - ${MODEL_CACHE_DIR:-./models}/huggingface:/home/appuser/.cache/huggingface
      - ${MODEL_CACHE_DIR:-./models}/opensearch-ml:/ml-models
  celery-worker:
    volumes:
      - ${MODEL_CACHE_DIR:-./models}/torch:/home/appuser/.cache/torch
      - ${MODEL_CACHE_DIR:-./models}/nltk_data:/home/appuser/.cache/nltk_data
"""


def _run(snippet: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", f"set -euo pipefail\n{_STUBS}\nsource {_LIB}\n{snippet}\n"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _live(root: Path) -> Path:
    for sub, name, size in [
        ("huggingface", "model.bin", 10),
        ("nltk_data", "punkt.pickle", 10),
        ("engine", "engine-provision.json", 10),
        ("torch", "hub/checkpoints/big.pt", 2 * 1024 * 1024),
        ("torch", "hub/small.json", 10),
        ("sentence-transformers", "minilm/model.safetensors", 2 * 1024 * 1024),
        ("opensearch-ml", "model_manifest.json", 10),
    ]:
        path = root / sub / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
    return root


def test_the_from_compose_names_its_cache_trees(tmp_path):
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(_FROM_COMPOSE, encoding="utf-8")
    proc = _run(f'mc_compose_cache_subdirs "{compose}"')
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split() == sorted(
        ["huggingface", "nltk_data", "opensearch-ml", "sentence-transformers", "torch"]
    )


def test_the_shared_cache_holds_every_tree_the_from_release_mounts(tmp_path):
    live = _live(tmp_path / "models")
    shared = tmp_path / "shared"
    compose = tmp_path / "docker-compose.yml"
    compose.write_text(_FROM_COMPOSE, encoding="utf-8")
    proc = _run(
        f'mc_live_cache_dir() {{ echo "{live}"; }}\n'
        "mc_require_engine_models() { :; }\n"
        f'mapfile -t extra < <(mc_compose_cache_subdirs "{compose}")\n'
        f'mc_prepare_shared_cache "{shared}" "${{extra[@]}}"\n'
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    for rel in (
        "torch/hub/checkpoints/big.pt",
        "torch/hub/small.json",
        "sentence-transformers/minilm/model.safetensors",
        "opensearch-ml/model_manifest.json",
    ):
        assert (shared / rel).is_file(), rel
    # A big immutable weight is the live inode; a small file the old release may rewrite is not.
    assert (
        os.stat(shared / "torch/hub/checkpoints/big.pt").st_ino
        == os.stat(live / "torch/hub/checkpoints/big.pt").st_ino
    )
    assert (
        os.stat(shared / "opensearch-ml/model_manifest.json").st_ino
        != os.stat(live / "opensearch-ml/model_manifest.json").st_ino
    )


def test_a_reused_cache_is_topped_up_with_the_from_trees(tmp_path):
    live = _live(tmp_path / "models")
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / ".seeded-from-live").touch()
    proc = _run(
        f'mc_live_cache_dir() {{ echo "{live}"; }}\n'
        "mc_require_engine_models() { :; }\n"
        f'mc_prepare_shared_cache "{shared}" torch sentence-transformers\n'
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (shared / "torch/hub/checkpoints/big.pt").is_file()
    assert (shared / "sentence-transformers/minilm/model.safetensors").is_file()


def test_phase_03_derives_the_set_from_the_from_release():
    setup = (_LIB.parent / "upgrade-phases-setup.sh").read_text(encoding="utf-8")
    assert 'mc_compose_cache_subdirs "$worktree/docker-compose.yml" "$worktree/$prod"' in setup
    assert 'mc_prepare_shared_cache "$model_cache" "${from_cache_trees[@]}"' in setup
