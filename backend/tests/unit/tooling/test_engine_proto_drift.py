"""The committed engine stubs equal what the proto generates, and the check notices when not.

Runs ``scripts/build/gen-engine-proto.sh --check`` with this interpreter, which must hold the
``grpcio-tools`` pin of ``requirements-dev.txt`` (the script refuses any other version, exit 2,
so a missing generator fails here rather than skipping).
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404 - runs the repo's own generator script
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "build" / "gen-engine-proto.sh"
_PROTO = _REPO / "engine" / "proto" / "ot_engine" / "v1" / "engine.proto"


def _check(*extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # nosec B603 - fixed argv
        [str(_SCRIPT), "--check", "--python", sys.executable, *extra],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def test_committed_stubs_match_the_proto() -> None:
    proc = _check()

    assert proc.returncode == 0, proc.stderr


def test_check_fails_on_an_unregenerated_proto_change(tmp_path: Path) -> None:
    copy = tmp_path / "ot_engine" / "v1" / "engine.proto"
    copy.parent.mkdir(parents=True)
    shutil.copy(_PROTO, copy)
    with copy.open("a") as fh:
        fh.write("\n// Added by the drift test.\nmessage DriftProbe {\n  string probe = 1;\n}\n")

    proc = _check("--proto-root", str(tmp_path))

    assert proc.returncode == 1, proc.stderr
    assert "engine_pb2.py is out of date" in proc.stderr
