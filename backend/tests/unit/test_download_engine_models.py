"""``download_engine_models`` (scripts/download-models.sh) provisions every set the engine serves.

The step runs the engine image as one-shot containers. Here ``docker`` is a stub that records each
call and answers ``models list`` with a set list, so the test needs no Docker and no network: it
pins that every listed set is pulled and verified (not only ``diar``) and that every native
Whisper set is exported after its pull.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from tests.unit._shell_extract import DOWNLOADER
from tests.unit._shell_extract import extract_function

SETS = ["diar", "gender", "vad", "whisper-large-v3-turbo-native", "parakeet-tdt-0_6b-v3"]


def _run(tmp_path: Path) -> list[str]:
    calls = tmp_path / "calls"
    stub = tmp_path / "bin" / "docker"
    stub.parent.mkdir()
    listing = "\\n".join(SETS)
    stub.write_text(
        "#!/bin/bash\n"
        f'echo "$*" >> "{calls}"\n'
        'case "$*" in\n'
        f'  *" models list"*) printf "{listing}\\n" ;;\n'
        "esac\n"
    )
    stub.chmod(0o755)
    script = "\n".join(
        [
            "print_info() { :; }",
            'print_warning() { echo "WARN $*"; }',
            'print_error() { echo "ERR $*"; }',
            extract_function(DOWNLOADER, "download_engine_models"),
            f'MODEL_CACHE_DIR="{tmp_path / "models"}"',
            "download_engine_models",
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": f"{stub.parent}:/usr/bin:/bin", "OT_ENGINE_MODELS": "true"},
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return calls.read_text().splitlines()


def test_every_listed_set_is_pulled_and_verified(tmp_path: Path) -> None:
    calls = _run(tmp_path)
    for name in SETS:
        assert any(c.endswith(f"models pull --set {name}") for c in calls), (name, calls)
        assert any(c.endswith(f"models verify --set {name}") for c in calls), (name, calls)


def test_native_whisper_sets_are_exported_after_their_pull(tmp_path: Path) -> None:
    calls = _run(tmp_path)
    export = [i for i, c in enumerate(calls) if "models export-whisper" in c]
    assert [calls[i].split()[-1] for i in export] == ["whisper-large-v3-turbo"], calls
    pull = next(i for i, c in enumerate(calls) if c.endswith("--set whisper-large-v3-turbo-native"))
    assert export[0] > pull
