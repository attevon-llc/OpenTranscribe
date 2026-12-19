"""The gate container keeps a shared bytecode cache so each pytest process does not recompile.

The test image sets PYTHONDONTWRITEBYTECODE=1, which also stops pytest caching its assertion-rewritten
test modules (``_pytest/assertion/rewrite.py`` writes only when ``not sys.dont_write_bytecode``), so
every gate pytest process recompiled ``app/`` and every test module. The shim turns writing back on and
points ``PYTHONPYCACHEPREFIX`` at one directory in the main checkout (docs.python.org/3/using/cmdline.html),
which also keeps the tree free of ``.pyc`` files and shares the cache across worktrees.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3].parent
_SHIM = _REPO / "scripts" / "test" / "gate-container-python.sh"


def _argv(tmp_path: Path, root: Path, extra: dict[str, str] | None = None) -> list[str]:
    cache = tmp_path / "models"
    cache.mkdir(exist_ok=True)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "OT_GC_IMAGE": "img:test",
        "OT_GC_ROOT": str(root),
        "OT_GC_MODEL_CACHE_DIR": str(cache),
        **(extra or {}),
    }
    proc = subprocess.run(
        [str(_SHIM), "--dry-run", "-m", "pytest", "tests/unit", "-q"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 4, proc.stderr
    return shlex.split(proc.stdout.strip())


def _env_values(words: list[str]) -> list[str]:
    return [words[i + 1] for i, w in enumerate(words) if w == "-e"]


def test_bytecode_writing_is_switched_back_on(tmp_path: Path) -> None:
    root = tmp_path / "co"
    (root / "backend").mkdir(parents=True)
    # Empty value is "not set" to Python, which overrides the image's PYTHONDONTWRITEBYTECODE=1.
    assert "PYTHONDONTWRITEBYTECODE=" in _env_values(_argv(tmp_path, root))


def test_a_host_value_cannot_switch_it_off_again(tmp_path: Path) -> None:
    root = tmp_path / "co"
    (root / "backend").mkdir(parents=True)
    words = _argv(tmp_path, root, {"PYTHONDONTWRITEBYTECODE": "1"})
    values = _env_values(words)
    # Docker applies -e flags in order: the explicit empty value must come after the by-name one.
    assert values.index("PYTHONDONTWRITEBYTECODE=") > values.index("PYTHONDONTWRITEBYTECODE")


def test_the_cache_lives_in_the_main_checkout_and_is_mounted_for_a_worktree(tmp_path: Path) -> None:
    root, main = tmp_path / "wt", tmp_path / "main"
    (root / "backend").mkdir(parents=True)
    main.mkdir()
    words = _argv(tmp_path, root, {"OT_GC_GIT_COMMON_DIR": f"{main}/.git"})
    prefix = main / ".claude" / "tmp" / "gate-pycache"
    assert f"PYTHONPYCACHEPREFIX={prefix}" in _env_values(words)
    assert f"type=bind,src={prefix},dst={prefix}" in words
    assert prefix.is_dir()


def test_without_a_worktree_the_cache_is_under_the_checkout(tmp_path: Path) -> None:
    root = tmp_path / "co"
    (root / "backend").mkdir(parents=True)
    words = _argv(tmp_path, root)
    assert f"PYTHONPYCACHEPREFIX={root}/.claude/tmp/gate-pycache" in _env_values(words)
