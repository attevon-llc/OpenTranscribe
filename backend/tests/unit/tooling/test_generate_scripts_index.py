"""Tests for ``scripts/build/generate-scripts-index.py``, on a throwaway git tree."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "build" / "generate-scripts-index.py"
_README = "# Scripts\n\n<!-- BEGIN GENERATED -->\n<!-- END GENERATED -->\n"


def _tree(root: Path) -> Path:
    files = {
        "scripts/README.md": _README,
        "scripts/ops/run.sh": "#!/bin/bash\n# Runs the thing.\n# More detail.\nset -e\n",
        "scripts/guards/check.py": '"""Check the thing.\n\nLong text.\n"""\n',
        "scripts/lib/helper.sh": "# sourced, never listed\n",
    }
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    return root


def _run(root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--root", str(root), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
def test_stale_index_fails_check_then_generation_makes_it_pass(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert _run(root, "--check").returncode == 1
    assert _run(root).returncode == 0
    assert _run(root, "--check").returncode == 0
    text = (root / "scripts" / "README.md").read_text(encoding="utf-8")
    assert "| `scripts/ops/run.sh` | Runs the thing. |" in text
    assert "| `scripts/guards/check.py` | Check the thing. |" in text
    assert "helper.sh" not in text


@pytest.mark.unit
def test_a_new_script_makes_the_index_stale(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    _run(root)
    (root / "scripts/ops/new.sh").write_text("# Brand new.\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    assert _run(root, "--check").returncode == 1


@pytest.mark.unit
def test_missing_markers_is_an_error(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / "scripts/README.md").write_text("# no markers\n", encoding="utf-8")
    assert _run(root, "--check").returncode == 2


@pytest.mark.unit
def test_a_header_after_a_bare_comment_line_is_read(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / "scripts/ops/spaced.sh").write_text(
        "#!/bin/bash\n#\n# Spaced header sentence. More.\n#\n# Usage below.\nset -e\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    assert _run(root).returncode == 0
    readme = (root / "scripts/README.md").read_text(encoding="utf-8")
    assert "| `scripts/ops/spaced.sh` | Spaced header sentence. |" in readme
    assert "no header comment" not in readme
