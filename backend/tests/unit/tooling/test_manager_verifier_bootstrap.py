"""A 0.6.x install upgrades with only the new opentranscribe.sh in hand, and verification stays fail-closed.

The documented upgrade from 0.6.x is: fetch the new release's ``opentranscribe.sh``, then run
``./opentranscribe.sh update-full``. A 0.6.x install has no ``scripts/lib/release-verify.sh``, so the
manager loads the verifier itself: the install's copy or the target release's, accepted only when its
digest (keyring body left out) equals ``OT_RELEASE_VERIFY_SHA256`` stamped in the manager, with the
manager's OWN keyring. The script the user fetched is the trust root; nothing fetched can widen it.

Each case runs the real ``opentranscribe.sh`` through its dispatcher in a 0.6.x-shaped tree, with
``curl`` and ``docker`` stubs on PATH (no network, no Docker) and a throwaway P-256 key standing in for
the release key, swapped into the manager copy the way the release rehearsal swaps it. ``openssl`` is
required, as it is by the manager itself (it refuses to verify without it), so a host without it
fails here rather than skipping.
"""

from __future__ import annotations

import hashlib
import re
import stat
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling.test_release_signing_verify import Server
from tests.unit.tooling.test_release_signing_verify import new_key

ROOT = Path(__file__).resolve().parents[4]
MANAGER = ROOT / "opentranscribe.sh"
LIB = ROOT / "scripts" / "lib" / "release-verify.sh"
TAG = "v9.9.9"
RAW_BASE = "https://raw.githubusercontent.com/o/r"
KEYRING = re.compile(r"(<<'OT_RELEASE_KEYRING'\n)(.*?)(^OT_RELEASE_KEYRING\n)", re.S | re.M)
NEW_MANAGER = '#!/bin/bash\necho "NEW_MANAGER $*" > handover.log\n'


def _with_keyring(text: str, pub: Path) -> str:
    """``text`` with the body of its first keyring heredoc replaced by public key ``pub``."""
    body = pub.read_text().strip() + "\n"
    return KEYRING.sub(lambda m: m.group(1) + body + m.group(3), text, count=1)


def _docker_stub(bin_dir: Path) -> None:
    docker = bin_dir / "docker"
    docker.write_text(
        '#!/bin/bash\ncase "$*" in "compose version --short") echo 2.29.1 ;; esac\nexit 0\n'
    )
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)


def _old_install(tmp: Path, pub: Path) -> Path:
    """A 0.6.x tree: .env, base compose file and manifest, no scripts/lib; the NEW manager fetched in."""
    install = tmp / "install"
    install.mkdir()
    (install / ".env").write_text(f"OT_IMAGE_TAG={TAG}\n")
    (install / "docker-compose.yml").write_text("# 0.6.1\n")
    (install / "release-manifest.txt").write_text("docker-compose.yml\nopentranscribe.sh\texec\n")
    manager = install / "opentranscribe.sh"
    manager.write_text(_with_keyring(MANAGER.read_text(), pub))
    manager.chmod(0o755)
    return install


def _release(srv: Server, key: Path, lib_text: str | None = None) -> dict[str, str]:
    """Serve and sign a release whose manifest ships the verifier and a stand-in new manager.

    ``lib_text`` replaces the verifier in the signed list too, so only the manager's pin and keyring
    can stop it.
    """
    files = {
        "release-manifest.txt": (
            "docker-compose.yml\nopentranscribe.sh\texec\nscripts/lib/release-verify.sh\texec\n"
        ),
        "docker-compose.yml": "# 9.9.9\n",
        "opentranscribe.sh": NEW_MANAGER,
        "scripts/lib/release-verify.sh": LIB.read_text() if lib_text is None else lib_text,
    }
    srv.publish(TAG, files, key)
    for path, content in files.items():
        srv.put_file(path, content)
    return files


def _update_full(tmp: Path, srv: Server, install: Path) -> subprocess.CompletedProcess[str]:
    _docker_stub(srv.bin)
    return subprocess.run(
        ["bash", "./opentranscribe.sh", "update-full"],
        cwd=install,
        capture_output=True,
        text=True,
        timeout=120,
        env={
            "PATH": f"{srv.bin}:/usr/bin:/bin",
            "HOME": str(tmp),
            "TMPDIR": str(tmp),
            "STUB_ROOT": str(srv.root),
            "OPENTR_NO_ENV_LINK": "1",
            "OPENTRANSCRIBE_BRANCH": TAG,
            "OPENTRANSCRIBE_RAW_BASE": RAW_BASE,
            "OPENTRANSCRIBE_RELEASE_ASSET_BASE": "https://github.com/o/r/releases/download/" + TAG,
        },
        check=False,
    )


def _assert_refused_untouched(proc: subprocess.CompletedProcess[str], install: Path) -> str:
    out = proc.stdout + proc.stderr
    assert proc.returncode != 0, out
    assert not (install / "handover.log").exists(), out
    assert (install / "docker-compose.yml").read_text() == "# 0.6.1\n", out
    assert not list(install.rglob("*.new")), out
    return out


@pytest.fixture
def keys(tmp_path: Path):
    key, pub = new_key(tmp_path, "release")
    return key, pub


def test_a_0_6_install_with_only_the_new_manager_upgrades_and_hands_over(tmp_path, keys):
    key, pub = keys
    srv = Server(tmp_path)
    _release(srv, key)
    install = _old_install(tmp_path, pub)

    proc = _update_full(tmp_path, srv, install)

    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    assert (install / "handover.log").read_text().strip() == "NEW_MANAGER update-full --continue"
    assert (install / "docker-compose.yml").read_text() == "# 9.9.9\n"
    assert (install / "scripts/lib/release-verify.sh").read_text() == LIB.read_text()


def test_a_tampered_verifier_is_refused_before_anything_changes(tmp_path, keys):
    key, pub = keys
    srv = Server(tmp_path)
    tampered = LIB.read_text().replace(
        "release_signing_any_signature_valid() {",
        "release_signing_any_signature_valid() {\n    return 0",
        1,
    )
    assert tampered != LIB.read_text()
    _release(srv, key, lib_text=tampered)
    install = _old_install(tmp_path, pub)

    out = _assert_refused_untouched(_update_full(tmp_path, srv, install), install)
    assert "release verifier" in out and "does not match" in out, out


def test_a_missing_verifier_is_refused(tmp_path, keys):
    key, pub = keys
    srv = Server(tmp_path)
    _release(srv, key)
    (srv.root / "files" / "scripts" / "lib" / "release-verify.sh").unlink()
    install = _old_install(tmp_path, pub)

    out = _assert_refused_untouched(_update_full(tmp_path, srv, install), install)
    assert "Could not fetch the release verifier" in out, out


def test_a_fetched_verifier_cannot_bring_its_own_keyring(tmp_path, keys):
    """The digest leaves the keyring body out, so the keyring that counts must be the manager's."""
    key, pub = keys
    srv = Server(tmp_path)
    evil_key, evil_pub = new_key(tmp_path, "attacker")
    _release(srv, evil_key, lib_text=_with_keyring(LIB.read_text(), evil_pub))
    install = _old_install(tmp_path, pub)

    out = _assert_refused_untouched(_update_full(tmp_path, srv, install), install)
    assert "INVALID" in out, out


def test_a_tampered_local_verifier_is_not_trusted(tmp_path, keys):
    """An install's own copy is used only when it matches the pin; otherwise the release's is fetched."""
    key, pub = keys
    srv = Server(tmp_path)
    _release(srv, key)
    install = _old_install(tmp_path, pub)
    local = install / "scripts" / "lib" / "release-verify.sh"
    local.parent.mkdir(parents=True)
    local.write_text(LIB.read_text().replace("return 1", "return 0"))

    proc = _update_full(tmp_path, srv, install)

    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    assert "Fetching the release verifier" in out, out
    assert local.read_text() == LIB.read_text()


def _digest_without_keyring(text: str) -> str:
    return hashlib.sha256(KEYRING.sub(r"\1\3", text, count=1).encode()).hexdigest()


def test_the_manager_pins_the_verifier_of_this_tree():
    pin = re.search(r'^OT_RELEASE_VERIFY_SHA256="([0-9a-f]{64})"$', MANAGER.read_text(), re.M)
    assert pin, "opentranscribe.sh has no OT_RELEASE_VERIFY_SHA256 pin"
    assert pin.group(1) == _digest_without_keyring(LIB.read_text()), (
        "the pin is stale: run scripts/release/signing-keys.sh sync"
    )


def test_the_manager_keyring_is_the_library_keyring():
    manager = KEYRING.search(MANAGER.read_text())
    library = KEYRING.search(LIB.read_text())
    assert manager and library
    assert manager.group(2) == library.group(2), "run scripts/release/signing-keys.sh sync"
