"""An empty ``OPENSEARCH_EMBEDDING_MODE=`` line means "unset", not an invalid mode.

``.env`` files and compose pass a blank value straight through, and the field default is read
from the environment when ``app.core.config`` is imported, so the check runs in a fresh
interpreter.
"""

import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[3]
_CODE = "from app.core.config import Settings; print(Settings().OPENSEARCH_EMBEDDING_MODE)"


def _mode_with(value: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "OPENSEARCH_EMBEDDING_MODE"}
    env["OPENSEARCH_EMBEDDING_MODE"] = value
    return subprocess.run(
        [sys.executable, "-c", _CODE],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_empty_value_uses_the_default():
    proc = _mode_with("")
    assert proc.returncode == 0, proc.stderr[-800:]
    assert proc.stdout.strip() == "local"


def test_typo_is_still_rejected():
    proc = _mode_with("app")
    assert proc.returncode != 0
    assert "OPENSEARCH_EMBEDDING_MODE" in proc.stderr
