"""``scripts/lib/live_keys.sh`` creates the live token key once and says its ``kid`` every time.

Runs the real script (and the two standalone launchers' copies of its algorithm) in a throwaway
directory with the host's ``openssl``. The ``kid`` is checked against an independent computation
(SHA-256 of the DER SubjectPublicKeyInfo through ``cryptography``), the value the API puts in the
token header.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from tests.unit.support._shell_extract import INSTALLER
from tests.unit.support._shell_extract import MANAGER
from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function

pytestmark = [
    pytest.mark.unit,
    pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl is the tool under test"),
]

SCRIPT = REPO_ROOT / "scripts" / "lib" / "live_keys.sh"
KID = re.compile(r"^[0-9a-f]{16}$")


def _run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *args], cwd=cwd, capture_output=True, text=True, check=False
    )


def _expected_kid(private_pem: Path) -> str:
    key = serialization.load_pem_private_key(private_pem.read_bytes(), password=None)
    der = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return hashlib.sha256(der).hexdigest()[:16]


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_help_documents_the_command_and_exits_zero(tmp_path):
    result = _run("--help", cwd=tmp_path)

    assert result.returncode == 0
    assert "ensure" in result.stdout
    assert "live-keys/<kid>.pub.pem" in result.stdout


def test_an_unknown_command_is_refused(tmp_path):
    assert _run("explode", cwd=tmp_path).returncode == 2


def test_ensure_creates_the_pair_and_prints_the_kid_twice_the_same(tmp_path):
    key = tmp_path / "secrets" / "ot_live_token_key"

    first = _run("ensure", str(key), cwd=tmp_path)
    private_bytes = key.read_bytes()
    second = _run("ensure", str(key), cwd=tmp_path)

    assert first.returncode == second.returncode == 0, first.stderr + second.stderr
    kid = first.stdout.strip()
    assert KID.match(kid)
    assert second.stdout.strip() == kid
    assert kid == _expected_kid(key)
    assert key.read_bytes() == private_bytes, "a second run must never replace the key"
    assert _mode(key) == 0o600
    public = key.parent / "live-keys" / f"{kid}.pub.pem"
    assert public.read_bytes().startswith(b"-----BEGIN PUBLIC KEY-----")
    assert _mode(public) == 0o644
    assert [p.name for p in public.parent.iterdir()] == [public.name]
    assert "BEGIN" not in first.stdout + first.stderr, "nothing secret is printed"


def test_a_missing_public_file_is_recreated_and_the_private_key_is_kept(tmp_path):
    key = tmp_path / "ot_live_token_key"
    kid = _run("ensure", str(key), cwd=tmp_path).stdout.strip()
    (tmp_path / "live-keys" / f"{kid}.pub.pem").unlink()

    again = _run("ensure", str(key), cwd=tmp_path)

    assert again.stdout.strip() == kid
    assert (tmp_path / "live-keys" / f"{kid}.pub.pem").is_file()


def test_the_default_location_is_secrets_under_the_working_directory(tmp_path):
    result = _run("ensure", cwd=tmp_path)

    assert result.returncode == 0
    assert (tmp_path / "secrets" / "ot_live_token_key").is_file()


@pytest.mark.parametrize(
    ("script", "function"),
    [(INSTALLER, "_create_live_keys"), (MANAGER, "ensure_live_keys")],
    ids=["setup-opentranscribe.sh", "opentranscribe.sh"],
)
def test_the_standalone_launchers_make_the_same_key_files_as_the_library(
    tmp_path, script, function
):
    """The launchers cannot source the library, so each carries the algorithm; the same private
    key must give the same ``kid`` file name, mode and export in all three."""
    reference = tmp_path / "reference" / "ot_live_token_key"
    kid = _run("ensure", str(reference), cwd=tmp_path).stdout.strip()
    copy_dir = tmp_path / "copy"
    copy_dir.mkdir()
    shutil.copy(reference, copy_dir / "ot_live_token_key")
    body = extract_function(script, function)

    result = subprocess.run(
        ["bash", "-c", f'{body}\n{function}\necho "$OT_LIVE_KEY_FILE|$OT_LIVE_PUBLIC_KEYS_DIR"'],
        cwd=copy_dir,
        env={**os.environ, "OT_LIVE_KEY_FILE": "./ot_live_token_key"},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "./ot_live_token_key|./live-keys"
    public = copy_dir / "live-keys" / f"{kid}.pub.pem"
    assert public.read_bytes() == (reference.parent / "live-keys" / f"{kid}.pub.pem").read_bytes()
    assert _mode(public) == 0o644


def test_a_launcher_without_openssl_still_starts_and_says_why(tmp_path):
    body = extract_function(MANAGER, "ensure_live_keys")

    result = subprocess.run(
        ["bash", "-c", f"{body}\nPATH=/nonexistent ensure_live_keys"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert "live transcription stays unavailable" in result.stdout
