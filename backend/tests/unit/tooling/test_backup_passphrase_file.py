"""`backup --encrypt --passphrase-file` and `.gpg` restore run gpg unattended (GnuPG batch mode).

The real `scripts/lib/backup.sh` runs with a fake `gpg` and `docker` on PATH; the fake gpg records
its arguments. The passphrase must never reach an argument, and a file that is not owner-only is
refused before gpg or docker run.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
BACKUP_SH = REPO_ROOT / "scripts" / "lib" / "backup.sh"
SECRET = "correct-horse-battery-staple"

FAKE_GPG = """#!/bin/bash
echo "$@" >>"$GPG_LOG"
out=""
while [ $# -gt 0 ]; do
    [ "$1" = "--output" ] && out="$2"
    shift
done
# Like real gpg, read all of stdin: exiting early breaks the pipe from a slow dump (SIGPIPE).
[ -n "$out" ] && cat >"$out"
exit 0
"""

FAKE_DOCKER = '#!/bin/bash\necho "-- PostgreSQL database dump"\n'

HARNESS = """
set -u
source "$BACKUP_SH"
voiceprint_artifact_path() { echo "${1%.gpg}.voiceprints.json"; }
os_export_speaker_indices() { echo '{}' >"$2"; }
backup_database "" "./opentr.sh" "$@"
"""


def _run(tmp_path: Path, *args: str) -> tuple[subprocess.CompletedProcess[str], str]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, body in (("gpg", FAKE_GPG), ("docker", FAKE_DOCKER)):
        path = bindir / name
        path.write_text(body)
        path.chmod(0o755)
    log = tmp_path / "gpg.log"
    log.write_text("")
    env = {
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "BACKUP_SH": str(BACKUP_SH),
        "GPG_LOG": str(log),
    }
    result = subprocess.run(
        ["bash", "-c", HARNESS, "bash", *args],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return result, log.read_text()


def _passfile(tmp_path: Path, mode: int) -> Path:
    path = tmp_path / "pass.txt"
    path.write_text(SECRET)
    path.chmod(mode)
    return path


def test_encrypt_passes_batch_loopback_and_file_never_the_secret(tmp_path):
    passfile = _passfile(tmp_path, 0o600)
    result, log = _run(tmp_path, "--encrypt", "--passphrase-file", str(passfile))
    assert result.returncode == 0, result.stdout + result.stderr
    calls = log.strip().splitlines()
    assert len(calls) == 2, "dump and voiceprint artifact are both encrypted"
    for call in calls:
        assert "--batch" in call
        assert "--pinentry-mode loopback" in call
        assert f"--passphrase-file {passfile}" in call
    assert SECRET not in log
    assert SECRET not in result.stdout + result.stderr


def test_group_readable_passphrase_file_is_refused(tmp_path):
    passfile = _passfile(tmp_path, 0o640)
    result, log = _run(tmp_path, "--encrypt", "--passphrase-file", str(passfile))
    assert result.returncode != 0
    assert "600" in result.stdout + result.stderr
    assert log == "", "gpg must not run with a loose passphrase file"


def test_default_stays_interactive(tmp_path):
    result, log = _run(tmp_path, "--encrypt")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "--batch" not in log
    assert "--passphrase-file" not in log


def test_passphrase_file_without_encrypt_is_refused(tmp_path):
    passfile = _passfile(tmp_path, 0o600)
    result, _ = _run(tmp_path, "--passphrase-file", str(passfile))
    assert result.returncode != 0
