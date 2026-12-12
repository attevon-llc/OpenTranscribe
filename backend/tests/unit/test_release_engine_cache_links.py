"""The shared model cache hard-links the engine's pinned weights and copies what the engine writes.

The engine tree was a 78 GB real copy per host. It is now linked, which is only safe if no write
into the cache can reach the live `models/` inode. These tests run the real `lib/model-cache.sh`
against real trees: a link check that only greps would pass a seeder that links nothing.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
LIB_DIR = REPO_ROOT / "scripts" / "release-tests" / "lib"
MODEL_CACHE_LIB = LIB_DIR / "model-cache.sh"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(not MODEL_CACHE_LIB.exists(), reason="model-cache lib missing"),
]

_GR_STUBS = (
    'gr_log(){ echo "LOG: $*" >&2; }; gr_ok(){ echo "OK: $*" >&2; }; '
    'gr_warn(){ echo "WARN: $*" >&2; }; gr_die(){ echo "DIE: $*" >&2; exit 1; }; '
)
WRITABLE = [
    "engine-provision.json",
    "model-precision.json",
    "licences/acceptances.jsonl",
    "tune/speakrs.json",
    "tune/.tune.lock",
    "cuda-cache/kernel.bin",
]


def _run(snippet: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    script = f"set -uo pipefail\n{_GR_STUBS}\nsource {MODEL_CACHE_LIB}\n{snippet}\n"
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env={"PATH": os.environ["PATH"], **(env or {})},
    )


def _live(tmp_path: Path) -> Path:
    live = tmp_path / "models"
    rev = live / "engine" / "vad" / "rev1"
    rev.mkdir(parents=True)
    (rev / "weights.bin").write_bytes(b"w" * (2 * 1024 * 1024))
    (rev / "config.json").write_text("{}")
    for rel in WRITABLE:
        f = live / "engine" / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("live\n")
    # a big file under a writable name must still be copied, not linked
    (live / "engine" / "cuda-cache" / "big.bin").write_bytes(b"c" * (2 * 1024 * 1024))
    return live


def _seed(live: Path, cache: Path) -> subprocess.CompletedProcess[str]:
    return _run(f'mc_seed_cache "{live}" "{cache}" engine')


def test_weights_are_hard_linked_and_writable_files_are_not(tmp_path: Path) -> None:
    live, cache = _live(tmp_path), tmp_path / "cache"
    proc = _seed(live, cache)
    assert proc.returncode == 0, proc.stderr

    w = "engine/vad/rev1/weights.bin"
    assert (live / w).stat().st_ino == (cache / w).stat().st_ino
    for name in [*WRITABLE, "cuda-cache/big.bin", "vad/rev1/config.json"]:
        rel = f"engine/{name}"
        a, b = live / rel, cache / rel
        assert b.exists(), rel
        assert a.stat().st_ino != b.stat().st_ino, f"{rel} is shared with models/"
        assert b.stat().st_nlink == 1, rel


def test_a_write_in_the_cache_never_reaches_models(tmp_path: Path) -> None:
    live, cache = _live(tmp_path), tmp_path / "cache"
    assert _seed(live, cache).returncode == 0
    before = {p: p.read_bytes() for p in live.rglob("*") if p.is_file()}

    for rel in WRITABLE:
        with (cache / "engine" / rel).open("a") as fh:  # in place, as the engine does
            fh.write("rehearsal\n")
    # what the engine does to a weight: write a new file and rename over it
    w = cache / "engine/vad/rev1/weights.bin"
    (w.parent / "weights.bin.partial").write_bytes(b"new")
    os.replace(w.parent / "weights.bin.partial", w)

    assert {p: p.read_bytes() for p in live.rglob("*") if p.is_file()} == before


def test_chown_script_skips_shared_inodes(tmp_path: Path) -> None:
    live, cache = _live(tmp_path), tmp_path / "cache"
    assert _seed(live, cache).returncode == 0
    shim = tmp_path / "shim"
    shim.mkdir()
    log = tmp_path / "calls.log"
    for tool in ("chown", "chmod"):
        (shim / tool).write_text(f'#!/bin/bash\nprintf "{tool} %s\\n" "$*" >> "{log}"\n')
        (shim / tool).chmod(0o755)

    proc = _run(
        f'eval "$(mc_scoped_chown_script "{cache}" 755)"',
        env={"PATH": f"{shim}:{os.environ['PATH']}"},
    )

    assert proc.returncode == 0, proc.stderr
    touched = log.read_text()
    assert "weights.bin" not in touched, "a hard-linked (live) inode would be chowned"
    assert str(cache / "engine/vad/rev1/config.json") in touched
    assert str(cache / "engine/vad/rev1") in touched  # directories are the cache's own


def test_cross_filesystem_seed_is_refused(tmp_path: Path) -> None:
    live, cache = _live(tmp_path), tmp_path / "cache"
    shim = tmp_path / "shim"
    shim.mkdir()
    # a different device number for anything under cache/
    (shim / "stat").write_text(
        '#!/bin/bash\ncase "${@: -1}" in */cache*) echo 2;; *) echo 1;; esac\n'
    )
    (shim / "stat").chmod(0o755)
    env = {"PATH": f"{shim}:{os.environ['PATH']}"}

    proc = _run(f'mc_seed_cache "{live}" "{cache}" engine', env)
    assert proc.returncode != 0
    assert "different filesystems" in proc.stderr
    assert not (cache / "engine" / "vad").exists()

    ok = _run(f'mc_seed_cache "{live}" "{cache}" engine', {**env, "MC_ALLOW_CROSS_FS_COPY": "1"})
    assert ok.returncode == 0, ok.stderr
