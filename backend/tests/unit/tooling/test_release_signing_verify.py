"""Signed update downloads: the verifier the installer/updater run, and the release-side signing tools.

Design: docs/design/update_signing_plan.md. Every test generates its own throwaway ECDSA P-256 key
with openssl inside the test; the repo ships no private key and its embedded keyring is empty until
the owner adds the real public key, so the verifier tests redefine ``release_signing_keyring``
after sourcing the real library. Nothing here touches the network: a ``curl`` stub on PATH serves a
local directory as both the release assets and the raw files.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import textwrap
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import INSTALLER
from tests.unit.support._shell_extract import MANAGER
from tests.unit.support._shell_extract import REPO_ROOT
from tests.unit.support._shell_extract import extract_function
from tests.unit.support._shell_extract import extract_release_verify_block
from tests.unit.tooling._fake_cosign import install_fake_cosign
from tests.unit.tooling._fake_cosign import read_cosign_calls

LIB = REPO_ROOT / "scripts" / "lib" / "release-verify.sh"
RELEASE_DIR = REPO_ROOT / "scripts" / "release"
TAG = "v9.9.9"

pytestmark = pytest.mark.skipif(
    shutil.which("openssl") is None or shutil.which("bash") is None,
    reason="openssl and bash are required",
)


def _sh(cmd: list[str], **kw) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def new_key(tmp: Path, name: str) -> tuple[Path, Path]:
    """A throwaway ECDSA P-256 key pair (private PEM, public PEM)."""
    priv, pub = tmp / f"{name}.key", tmp / f"{name}.pub.pem"
    assert (
        _sh(
            ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(priv)]
        ).returncode
        == 0
    )
    priv.chmod(0o600)
    assert _sh(["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)]).returncode == 0
    return priv, pub


def cosign_key(tmp: Path, name: str) -> tuple[Path, Path]:
    """A stand-in cosign key file backed by a real throwaway P-256 key, and its public PEM.

    The fake cosign (`_fake_cosign_bin.py`) prints this key's public half for `public-key` and really
    signs with it for `sign-blob`, so the signatures can still be checked with openssl.
    """
    real, pub = new_key(tmp, name)
    key = tmp / f"{name}.cosign.key"
    key.write_text(f"fake-cosign-key:openssl:{real}\n")
    key.chmod(0o600)
    return key, pub


def sign(priv: Path, data: Path, out: Path) -> None:
    assert (
        _sh(
            ["openssl", "dgst", "-sha256", "-sign", str(priv), "-out", str(out), str(data)]
        ).returncode
        == 0
    )


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


CURL_STUB = """#!/bin/bash
# Serves $STUB_ROOT: release assets from assets/, raw files from files/<path>. Like curl: with -w the
# HTTP status is printed and a missing file is a 404 with exit 0; without -f/-w a missing file exits 22.
url="" out="" status=0
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -w) status=1; shift ;;
    http*) url="$1" ;;
  esac
  shift
done
case "$url" in
  */release-artifacts.sums*) src="$STUB_ROOT/assets/${url##*/}" ;;
  *) src="$STUB_ROOT/files/$(printf '%s' "$url" | sed -E 's#^https://[^/]+/[^/]+/[^/]+/[^/]+/##')" ;;
esac
if [ -e "$STUB_ROOT/fail500" ]; then [ "$status" = 1 ] && printf 500; exit 0; fi
if [ ! -f "$src" ]; then
  [ "$status" = 1 ] && { printf 404; exit 0; }
  exit 22
fi
cp "$src" "$out"
[ "$status" = 1 ] && printf 200
exit 0
"""


class Server:
    """A fake release: ``files`` are the raw artifacts, ``assets`` the signed-sums assets."""

    def __init__(self, tmp: Path) -> None:
        self.root = tmp / "server"
        (self.root / "assets").mkdir(parents=True)
        (self.root / "files").mkdir()
        self.bin = tmp / "bin"
        self.bin.mkdir()
        stub = self.bin / "curl"
        stub.write_text(CURL_STUB)
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)

    def put_file(self, path: str, content: str) -> None:
        target = self.root / "files" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def publish(self, tag: str, entries: dict[str, str], key: Path) -> Path:
        """Write the sums for ``entries`` (path -> content) and sign them with ``key`` (one signature)."""
        sums = self.root / "assets" / "release-artifacts.sums"
        lines = [f"# opentranscribe-release-sums v1 {tag}"]
        lines += [f"{sha(c.encode())}  {p}" for p, c in entries.items()]
        sums.write_text("\n".join(lines) + "\n")
        for stale in self.root.glob("assets/release-artifacts.sums.sig*"):
            stale.unlink()
        sign(key, sums, self.root / "assets" / "release-artifacts.sums.sig")
        return sums


def run_lib(
    tmp: Path,
    server: Server,
    pubs: list[Path],
    body: str,
    env: dict[str, str] | None = None,
    library: str = "",
):
    """Define the real verifier (the library, or ``library`` text) with a test keyring and run ``body``."""
    ring = tmp / "keyring.pem"
    ring.write_text("".join(p.read_text() for p in pubs))
    script = (
        "set -uo pipefail\n"
        "RED=''; GREEN=''; YELLOW=''; BLUE=''; NC=''\n"
        + (library or f"source {LIB}\n")
        + f"release_signing_keyring() {{ cat {ring}; }}\n"
        + f"{textwrap.dedent(body)}\n"
    )
    return _sh(
        ["bash", "-c", script],
        env={
            "PATH": f"{server.bin}:/usr/bin:/bin",
            "STUB_ROOT": str(server.root),
            "TMPDIR": str(tmp),
            **(env or {}),
        },
    )


@pytest.fixture
def world(tmp_path: Path):
    srv = Server(tmp_path)
    key1, pub1 = new_key(tmp_path, "k1")
    entries = {
        "release-manifest.txt": "docker-compose.yml\n",
        "docker-compose.yml": "services: {}\n",
    }
    for path, content in entries.items():
        srv.put_file(path, content)
    return tmp_path, srv, key1, pub1, entries


def test_valid_signature_verifies_and_matching_file_is_accepted(world):
    tmp, srv, key1, pub1, entries = world
    srv.publish(TAG, entries, key1)
    staged = tmp / "staged"
    staged.write_text(entries["docker-compose.yml"])
    proc = run_lib(
        tmp,
        srv,
        [pub1],
        f'release_signing_begin {TAG} && echo "MODE=$RELEASE_SIGNING_MODE" && '
        f"release_signing_check_file {staged} docker-compose.yml && echo MATCH",
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "MODE=verified" in proc.stdout and "MATCH" in proc.stdout


def test_tampered_artifact_and_unlisted_path_are_refused(world):
    tmp, srv, key1, pub1, entries = world
    srv.publish(TAG, entries, key1)
    evil = tmp / "evil"
    evil.write_text("services: {evil: 1}\n")
    proc = run_lib(
        tmp,
        srv,
        [pub1],
        f"release_signing_begin {TAG} >/dev/null; "
        f'release_signing_check_file {evil} docker-compose.yml; echo "tampered=$?"; '
        f'release_signing_check_file {evil} not/in/the/list.sh; echo "unlisted=$?"',
    )
    assert "tampered=1" in proc.stdout and "unlisted=2" in proc.stdout, proc.stdout + proc.stderr


def test_signature_from_an_unlisted_key_is_rejected(world):
    tmp, srv, key1, pub1, entries = world
    other, _ = new_key(tmp, "attacker")
    srv.publish(TAG, entries, other)
    proc = run_lib(tmp, srv, [pub1], f"release_signing_begin {TAG}")
    assert proc.returncode != 0
    assert "INVALID" in proc.stderr


def test_modified_sums_after_signing_is_rejected(world):
    tmp, srv, key1, pub1, entries = world
    sums = srv.publish(TAG, entries, key1)
    sums.write_text(sums.read_text().replace(sha(b"services: {}\n"), sha(b"evil\n")))
    proc = run_lib(tmp, srv, [pub1], f"release_signing_begin {TAG}")
    assert proc.returncode != 0 and "INVALID" in proc.stderr


def test_unpublished_metadata_fails_closed_and_names_the_per_run_flag(world):
    tmp, srv, key1, pub1, entries = world
    proc = run_lib(tmp, srv, [pub1], f"release_signing_begin {TAG}")
    assert proc.returncode != 0
    assert "No signed release metadata" in proc.stderr
    assert "--allow-unsigned" in proc.stderr  # the documented way out is named


def test_published_sums_without_a_signature_are_refused_even_with_the_override(world):
    tmp, srv, key1, pub1, entries = world
    srv.publish(TAG, entries, key1)
    (srv.root / "assets" / "release-artifacts.sums.sig").unlink()
    proc = run_lib(
        tmp, srv, [pub1], f"release_signing_begin {TAG}", env={"RELEASE_ALLOW_UNSIGNED": "1"}
    )
    assert proc.returncode != 0 and "WITHOUT its signature" in proc.stderr


def test_sums_signed_for_another_release_are_not_replayable(world):
    tmp, srv, key1, pub1, entries = world
    srv.publish("v1.0.0", entries, key1)
    proc = run_lib(tmp, srv, [pub1], f"release_signing_begin {TAG}")
    assert proc.returncode != 0 and "does not describe" in proc.stderr


def test_empty_keyring_fails_closed_for_a_signed_release(world):
    tmp, srv, key1, _pub1, entries = world
    srv.publish(TAG, entries, key1)
    proc = run_lib(tmp, srv, [], f"release_signing_begin {TAG}")
    assert proc.returncode != 0 and "embeds no release signing key" in proc.stderr


def test_override_covers_only_a_ref_with_no_signed_metadata(world):
    tmp, srv, _key1, pub1, _entries = world  # nothing published at all
    proc = run_lib(
        tmp,
        srv,
        [pub1],
        f'release_signing_begin {TAG} && echo "MODE=$RELEASE_SIGNING_MODE"',
        env={"RELEASE_ALLOW_UNSIGNED": "1"},
    )
    assert proc.returncode == 0 and "MODE=unsigned" in proc.stdout
    assert "NOT verified" in proc.stderr


def test_override_never_masks_an_invalid_signature_or_an_unreachable_server(world):
    tmp, srv, key1, pub1, entries = world
    other, _ = new_key(tmp, "attacker")
    srv.publish(TAG, entries, other)  # signed, but by a key the keyring does not hold
    proc = run_lib(
        tmp, srv, [pub1], f"release_signing_begin {TAG}", env={"RELEASE_ALLOW_UNSIGNED": "1"}
    )
    assert proc.returncode != 0 and "INVALID" in proc.stderr
    (srv.root / "fail500").write_text("")  # server errors are not "no metadata"
    proc = run_lib(
        tmp, srv, [pub1], f"release_signing_begin {TAG}", env={"RELEASE_ALLOW_UNSIGNED": "1"}
    )
    assert proc.returncode != 0 and "HTTP 500" in proc.stderr


def test_a_signed_release_is_verified_even_when_the_override_is_set(world):
    tmp, srv, key1, pub1, entries = world
    srv.publish(TAG, entries, key1)
    proc = run_lib(
        tmp,
        srv,
        [pub1],
        f'release_signing_begin {TAG} && echo "MODE=$RELEASE_SIGNING_MODE"',
        env={"RELEASE_ALLOW_UNSIGNED": "1"},
    )
    assert "MODE=verified" in proc.stdout


@pytest.mark.parametrize(
    ("value", "ref", "expected"),
    [("true", TAG, "refused"), (TAG, TAG, "unsigned"), ("v1.0.0", TAG, "refused")],
)
def test_the_harness_env_override_names_exactly_one_ref(world, value, ref, expected):
    tmp, srv, _key1, pub1, _entries = world
    proc = run_lib(
        tmp,
        srv,
        [pub1],
        f'release_signing_begin {ref} && echo "MODE=$RELEASE_SIGNING_MODE"',
        env={"OPENTRANSCRIBE_ALLOW_UNSIGNED": value},
    )
    assert ("MODE=unsigned" in proc.stdout) == (expected == "unsigned")


def test_enforcement_fails_closed_when_verification_was_never_started(world):
    tmp, srv, _key1, pub1, entries = world
    staged = tmp / "staged"
    staged.write_text(entries["docker-compose.yml"])
    proc = run_lib(
        tmp,
        srv,
        [pub1],
        f'RELEASE_SIGNING_MODE=""; release_signing_check_staged {staged} docker-compose.yml; echo "staged=$?"; '
        f'release_signing_unlisted docker-compose.yml; echo "unlisted=$?"; '
        f'RELEASE_SIGNING_MODE=bogus; release_signing_check_staged {staged} docker-compose.yml; echo "bogus=$?"',
    )
    assert "staged=1" in proc.stdout and "unlisted=0" in proc.stdout and "bogus=1" in proc.stdout
    assert "was not initialised" in proc.stderr


def test_rotation_window_every_keyring_key_verifies_and_a_removed_key_does_not(world):
    """One signature by ONE key: an install verifies it while that key is in its keyring.

    The old key signs release N (installs holding only the old key accept it, and receive the keyring
    with both keys); release N+1 is signed by the new key and verifies once the new key is embedded.
    A keyring that no longer holds the signing key refuses it.
    """
    tmp, srv, key1, pub1, entries = world
    key2, pub2 = new_key(tmp, "k2")
    srv.publish(TAG, entries, key1)
    for ring in ([pub1], [pub1, pub2], [pub2, pub1]):
        proc = run_lib(tmp, srv, ring, f"release_signing_begin {TAG}")
        assert proc.returncode == 0, proc.stdout + proc.stderr
    assert run_lib(tmp, srv, [pub2], f"release_signing_begin {TAG}").returncode != 0
    srv.publish(TAG, entries, key2)
    assert run_lib(tmp, srv, [pub1], f"release_signing_begin {TAG}").returncode != 0
    assert run_lib(tmp, srv, [pub1, pub2], f"release_signing_begin {TAG}").returncode == 0


def test_a_second_signature_asset_is_not_read(world):
    """Only `release-artifacts.sums.sig` counts: a rotation never needs a second asset."""
    tmp, srv, key1, pub1, entries = world
    key2, pub2 = new_key(tmp, "k2")
    srv.publish(TAG, entries, key1)
    sign(
        key2,
        srv.root / "assets" / "release-artifacts.sums",
        srv.root / "assets" / "release-artifacts.sums.sig2",
    )
    assert run_lib(tmp, srv, [pub2], f"release_signing_begin {TAG}").returncode != 0


def test_installer_embeds_the_library_verbatim():
    assert (
        extract_release_verify_block(INSTALLER).splitlines()[1:-1]
        == LIB.read_text().splitlines()[1:]
    ), (
        "setup-opentranscribe.sh's embedded verifier differs from scripts/lib/release-verify.sh; "
        "run scripts/release/signing-keys.sh sync"
    )


# --- the real update-full download functions, driven through the verifier --------------------------

UPDATER_FUNCS = [
    "update_fetch_manifest",
    "update_download_artifact",
    "update_download_manifest_artifacts",
]


def run_update(tmp: Path, srv: Server, pubs: list[Path], mode_env: dict[str, str] | None = None):
    install = tmp / "install"
    install.mkdir(exist_ok=True)
    funcs = "\n".join(extract_function(MANAGER, n) for n in UPDATER_FUNCS)
    body = f"""
        resolve_default_branch() {{ echo master; }}
        {funcs}
        release_signing_begin {TAG} || exit 1
        update_fetch_manifest {TAG} https://raw.githubusercontent.com/o/r/{TAG}
        update_download_manifest_artifacts {TAG} https://raw.githubusercontent.com/o/r/{TAG}
    """
    # run from the install dir
    proc = run_lib(tmp, srv, pubs, f"cd {install}\n{body}", env=mode_env)
    return proc, install


def test_update_full_installs_only_files_matching_the_signed_hashes(world):
    tmp, srv, key1, pub1, entries = world
    srv.publish(TAG, entries, key1)
    proc, install = run_update(tmp, srv, [pub1])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (install / "docker-compose.yml").read_text() == entries["docker-compose.yml"]


def test_update_full_refuses_a_tampered_artifact_and_keeps_the_old_file(world):
    tmp, srv, key1, pub1, entries = world
    srv.publish(TAG, entries, key1)
    srv.put_file(
        "docker-compose.yml", "services: {evil: 1}\n"
    )  # served bytes differ from the signed hash
    install = tmp / "install"
    install.mkdir()
    (install / "docker-compose.yml").write_text("OLD\n")
    proc, _ = run_update(tmp, srv, [pub1])
    assert proc.returncode != 0
    assert "does not match the signed release hash" in proc.stdout
    assert (install / "docker-compose.yml").read_text() == "OLD\n"
    assert not (install / "docker-compose.yml.new").exists()


def test_update_full_refuses_a_manifest_path_missing_from_the_signed_list(world):
    tmp, srv, key1, pub1, entries = world
    entries = {
        "release-manifest.txt": "docker-compose.yml\nextra.sh\n",
        "docker-compose.yml": "services: {}\n",
    }
    for path, content in entries.items():
        srv.put_file(path, content)
    srv.put_file("extra.sh", "echo hi\n")
    signed = dict(entries.items())
    signed["release-manifest.txt"] = entries["release-manifest.txt"]
    del signed["docker-compose.yml"]  # signed list lacks a required path
    srv.publish(TAG, signed, key1)
    proc, install = run_update(tmp, srv, [pub1])
    assert proc.returncode != 0
    assert not (install / "extra.sh").exists() and not (install / "docker-compose.yml").exists()


def test_update_full_rejects_everything_when_the_signature_is_missing(world):
    tmp, srv, _key1, pub1, _entries = world
    proc, install = run_update(tmp, srv, [pub1])
    assert proc.returncode != 0
    assert not any(install.iterdir())


def _publish_raw_sums(srv: Server, key: Path, text: str) -> None:
    """A validly SIGNED list whose body is exactly ``text`` (no header, or a header and no file)."""
    sums = srv.root / "assets" / "release-artifacts.sums"
    sums.write_text(text)
    sign(key, sums, srv.root / "assets" / "release-artifacts.sums.sig")


SIGNED_LISTS_THAT_VERIFY_NOTHING = {
    "empty": "",
    "header-only": f"# opentranscribe-release-sums v1 {TAG}\n",
}


@pytest.mark.parametrize("kind", sorted(SIGNED_LISTS_THAT_VERIFY_NOTHING))
def test_update_full_refuses_a_signed_list_that_lists_no_file(world, kind):
    """Zero bytes, or a header and no file: the signature is valid and proves nothing about any file."""
    tmp, srv, key1, pub1, _entries = world
    _publish_raw_sums(srv, key1, SIGNED_LISTS_THAT_VERIFY_NOTHING[kind])
    install = tmp / "install"
    install.mkdir()
    (install / "docker-compose.yml").write_text("OLD\n")
    proc, _ = run_update(tmp, srv, [pub1])
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert (install / "docker-compose.yml").read_text() == "OLD\n"
    assert sorted(p.name for p in install.iterdir()) == ["docker-compose.yml"]


INSTALLER_FUNCS = [
    "resolve_default_branch",
    "fetch_release_manifest",
    "download_manifest_artifact",
    "download_release_manifest_artifacts",
]


def run_installer(tmp: Path, srv: Server, pubs: list[Path]):
    install = tmp / "install"
    install.mkdir(exist_ok=True)
    funcs = "\n".join(extract_function(INSTALLER, n) for n in INSTALLER_FUNCS)
    body = f"cd {install}\n{funcs}\nOPENTRANSCRIBE_BRANCH={TAG} download_release_manifest_artifacts"
    # The installer's own embedded copy of the verifier, not scripts/lib.
    proc = run_lib(tmp, srv, pubs, body, library=extract_release_verify_block(INSTALLER) + "\n")
    return proc, install


def test_installer_installs_signed_files_and_refuses_tampered_ones(world):
    tmp, srv, key1, pub1, entries = world
    srv.publish(TAG, entries, key1)
    proc, install = run_installer(tmp, srv, [pub1])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (install / "docker-compose.yml").read_text() == entries["docker-compose.yml"]

    srv.put_file("docker-compose.yml", "services: {evil: 1}\n")
    (install / "docker-compose.yml").unlink()
    proc, install = run_installer(tmp, srv, [pub1])
    assert proc.returncode != 0
    assert "does not match the signed release hash" in proc.stdout
    assert not (install / "docker-compose.yml").exists()


def test_installer_without_a_signature_fails_closed_before_downloading(world):
    tmp, srv, _key1, pub1, _entries = world
    proc, install = run_installer(tmp, srv, [pub1])
    assert proc.returncode != 0 and "No signed release metadata" in proc.stderr
    assert not any(install.iterdir())


@pytest.mark.parametrize("kind", sorted(SIGNED_LISTS_THAT_VERIFY_NOTHING))
def test_installer_refuses_a_signed_list_that_lists_no_file(world, kind):
    tmp, srv, key1, pub1, _entries = world
    _publish_raw_sums(srv, key1, SIGNED_LISTS_THAT_VERIFY_NOTHING[kind])
    install = tmp / "install"
    install.mkdir()
    (install / "docker-compose.yml").write_text("OLD\n")
    proc, _ = run_installer(tmp, srv, [pub1])
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert (install / "docker-compose.yml").read_text() == "OLD\n"
    assert sorted(p.name for p in install.iterdir()) == ["docker-compose.yml"]


def test_one_bad_file_leaves_every_live_file_untouched(world):
    """Two-phase install: a hash mismatch on the LAST file must not leave the first one replaced."""
    tmp, srv, key1, pub1, _entries = world
    entries = {
        "release-manifest.txt": "a.yml\nb.yml\n",
        "a.yml": "new a\n",
        "b.yml": "new b\n",
    }
    for path, content in entries.items():
        srv.put_file(path, content)
    srv.publish(TAG, entries, key1)
    srv.put_file("b.yml", "tampered b\n")
    install = tmp / "install"
    install.mkdir()
    (install / "a.yml").write_text("old a\n")
    (install / "b.yml").write_text("old b\n")
    (install / "release-manifest.txt").write_text("old manifest\n")
    proc, _ = run_update(tmp, srv, [pub1])
    assert proc.returncode != 0
    assert "Nothing was changed" in proc.stdout
    assert (install / "a.yml").read_text() == "old a\n"
    assert (install / "b.yml").read_text() == "old b\n"
    assert (install / "release-manifest.txt").read_text() == "old manifest\n"
    assert not list(install.glob("*.new"))


def test_an_optional_file_with_a_wrong_hash_is_fatal_not_skipped(world):
    tmp, srv, key1, pub1, _entries = world
    entries = {
        "release-manifest.txt": "a.yml\nextra.yml\toptional\n",
        "a.yml": "a\n",
        "extra.yml": "x\n",
    }
    for path, content in entries.items():
        srv.put_file(path, content)
    srv.publish(TAG, entries, key1)
    srv.put_file("extra.yml", "tampered\n")
    proc, install = run_update(tmp, srv, [pub1])
    assert proc.returncode != 0 and not (install / "a.yml").exists()


def test_a_good_release_replaces_everything_together_and_marks_exec(world):
    tmp, srv, key1, pub1, _entries = world
    entries = {
        "release-manifest.txt": "a.sh\texec\nb.yml\n",
        "a.sh": "#!/bin/bash\n",
        "b.yml": "b\n",
    }
    for path, content in entries.items():
        srv.put_file(path, content)
    srv.publish(TAG, entries, key1)
    proc, install = run_update(tmp, srv, [pub1])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (install / "release-manifest.txt").read_text() == entries["release-manifest.txt"]
    assert os.access(install / "a.sh", os.X_OK) and not os.access(install / "b.yml", os.X_OK)
    assert not list(install.glob("*.new"))


# --- update-full's command line, through the real dispatcher -------------------------------------


def run_manager(
    tmp: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the real opentranscribe.sh (its own dispatcher) in an empty directory."""
    work = tmp / "mgr"
    work.mkdir(exist_ok=True)
    return _sh(
        ["bash", str(MANAGER), *args],
        cwd=work,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp), "OPENTR_NO_ENV_LINK": "1", **(env or {})},
    )


def test_update_full_gets_past_argument_parsing_through_the_dispatcher(tmp_path):
    # The dispatcher passes the subcommand itself as $1. An empty directory has no .env, so reaching that
    # message proves the option loop accepted the call (it used to reject `update-full` itself: exit 2).
    for args in (
        ["update-full"],
        ["update-full", "--allow-unsigned"],
        ["update-full", "--allow-downgrade"],
    ):
        proc = run_manager(tmp_path, *args)
        assert proc.returncode == 1, (args, proc.stdout, proc.stderr)
        assert ".env file not found" in proc.stdout


def test_update_full_rejects_an_unknown_option_with_usage(tmp_path):
    proc = run_manager(tmp_path, "update-full", "--bogus")
    assert proc.returncode == 2
    assert "Unknown option for update-full: --bogus" in proc.stdout
    assert "--allow-unsigned" in proc.stdout and "--allow-downgrade" in proc.stdout


def run_update_full_prefix(tmp_path: Path, args: str, env: dict[str, str]) -> str:
    """cmd_update_full up to the signature step, with the heavy parts stubbed; prints what it saw."""
    funcs = extract_function(MANAGER, "cmd_update_full")
    script = (
        "RED=''; NC=''\n"
        "check_environment() { :; }\n"
        "resolve_config_ref() { echo v9.9.9; }\n"
        'update_require_signature() { echo "flag=${RELEASE_ALLOW_UNSIGNED} env=${OPENTRANSCRIBE_ALLOW_UNSIGNED-unset}"; exit 0; }\n'
        f"{funcs}\n"
        f"cmd_update_full {args}\n"
    )
    return (
        _sh(["bash", "-c", script], env={"PATH": "/usr/bin:/bin", **env})
        .stdout.strip()
        .splitlines()[-1]
    )


def test_the_override_is_a_per_run_flag_that_ignores_the_environment(tmp_path):
    leftover = {"OPENTRANSCRIBE_ALLOW_UNSIGNED": "v9.9.9", "RELEASE_ALLOW_UNSIGNED": "1"}
    assert run_update_full_prefix(tmp_path, "update-full", leftover) == "flag=0 env=unset"
    assert (
        run_update_full_prefix(tmp_path, "update-full --allow-unsigned", leftover)
        == "flag=1 env=unset"
    )


def test_the_installer_flag_sets_the_override_and_a_leftover_variable_does_not(tmp_path):
    funcs = extract_function(INSTALLER, "parse_installer_args")

    def run(args: str) -> str:
        script = f'RED=""; NC=""\n{funcs}\nparse_installer_args {args}\necho "flag=${{RELEASE_ALLOW_UNSIGNED}}"'
        return _sh(
            ["bash", "-c", script], env={"PATH": "/usr/bin:/bin", "RELEASE_ALLOW_UNSIGNED": "1"}
        ).stdout.strip()

    assert run("--cpu") == "flag=0"
    assert run("--allow-unsigned") == "flag=1"


# --- rollback protection ------------------------------------------------------------------------


def run_downgrade_check(
    tmp_path: Path, recorded: str | None, ref: str, allow: str, mode: str = "verified"
) -> subprocess.CompletedProcess[str]:
    work = tmp_path / "dg"
    work.mkdir(exist_ok=True)
    marker = work / ".opentranscribe-release"
    marker.unlink(missing_ok=True)
    if recorded is not None:
        marker.write_text(recorded + "\n")
    script = (
        "RED=''; YELLOW=''; NC=''\n"
        f"RELEASE_SIGNING_MODE={mode}\n"
        f"{extract_function(MANAGER, 'update_refuse_signed_downgrade')}\n"
        f"update_refuse_signed_downgrade {ref} {allow}\n"
    )
    return _sh(["bash", "-c", script], cwd=work, env={"PATH": "/usr/bin:/bin"})


@pytest.mark.parametrize(
    ("recorded", "ref", "allow", "refused"),
    [
        ("v0.7.1", "v0.7.0", "false", True),  # older signed release: refused
        ("v0.7.1", "v0.7.0", "true", False),  # --allow-downgrade
        ("v0.7.0", "v0.7.1", "false", False),  # upgrade
        ("v0.7.1", "v0.7.1", "false", False),  # same
        ("v0.7.10", "v0.7.9", "false", True),  # version sort, not string sort
        (None, "v0.7.0", "false", False),  # nothing recorded yet
    ],
)
def test_a_signed_release_older_than_the_installed_one_is_refused_unless_allowed(
    tmp_path, recorded, ref, allow, refused
):
    proc = run_downgrade_check(tmp_path, recorded, ref, allow)
    assert (proc.returncode != 0) == refused, proc.stdout + proc.stderr
    if refused:
        assert "--allow-downgrade" in proc.stdout


def test_the_downgrade_check_applies_only_to_verified_releases(tmp_path):
    assert (
        run_downgrade_check(tmp_path, "v0.7.1", "v0.7.0", "false", mode="unsigned").returncode == 0
    )


# --- the one other download path in opentranscribe.sh --------------------------------------------


def test_the_nginx_template_is_never_fetched_unverified(tmp_path):
    work = tmp_path / "ssl"
    (work / "scripts" / "ops").mkdir(parents=True)
    (work / "scripts" / "ops" / "generate-ssl-cert.sh").write_text("#!/bin/bash\n")
    (work / "deploy/compose").mkdir(parents=True)
    (work / "deploy/compose/docker-compose.nginx.yml").write_text("services: {}\n")
    srv = Server(tmp_path)
    called = tmp_path / "curl.called"
    (srv.bin / "curl").write_text(f"#!/bin/bash\necho called >> {called}\nexit 22\n")
    script = (
        "RED=''; YELLOW=''; NC=''\n"
        f"{extract_function(MANAGER, 'setup_ssl_check_prereqs')}\nsetup_ssl_check_prereqs\n"
    )
    proc = _sh(["bash", "-c", script], cwd=work, env={"PATH": f"{srv.bin}:/usr/bin:/bin"})
    assert proc.returncode == 1
    assert "update-full" in proc.stdout
    assert not called.exists()


# --- release side: sign-artifacts.sh / signing-keys.sh in a scratch repo ---------------------------


@pytest.fixture
def scratch_repo(tmp_path: Path):
    """A tiny git repo with the real signing scripts, a tagged manifest and an empty keyring."""
    repo = tmp_path / "repo"
    (repo / "scripts" / "lib").mkdir(parents=True)
    (repo / "scripts" / "release").mkdir(parents=True)
    # The scratch copy starts with an EMPTY keyring whatever the shipped library holds: after the owner's
    # `signing-keys.sh add-public` the real one is not empty, and these tests must still pass then.
    library = re.sub(
        r"(<<'OT_RELEASE_KEYRING'\n)(?:.*?\n)?(OT_RELEASE_KEYRING\n)",
        r"\1\2",
        LIB.read_text(),
        count=1,
        flags=re.DOTALL,
    )
    (repo / "scripts" / "lib" / "release-verify.sh").write_text(library)
    for name in ("signing-lib.sh", "signing-keys.sh", "sign-artifacts.sh"):
        shutil.copy(RELEASE_DIR / name, repo / "scripts" / "release" / name)
    for name in ("image-signing.sh", "cosign.pin"):
        shutil.copy(REPO_ROOT / "scripts" / "lib" / name, repo / "scripts" / "lib" / name)
    fake_env = install_fake_cosign(
        tmp_path / "fake-bin",
        tmp_path,
        repo / "scripts" / "lib" / "cosign.pin",
        tmp_path / "unused.pub",
    )
    (tmp_path / "fake-cosign-env.json").write_text(json.dumps(fake_env))
    marker = extract_release_verify_block(INSTALLER).splitlines()
    (repo / "setup-opentranscribe.sh").write_text(f"#!/bin/bash\n{marker[0]}\n{marker[-1]}\n")
    # empty keyring, like the shipped tree
    assert library.count("<<'OT_RELEASE_KEYRING'\nOT_RELEASE_KEYRING\n") == 1, (
        "scratch keyring is not empty"
    )
    (repo / "release-manifest.txt").write_text(
        "docker-compose.yml\nopentranscribe.sh\texec\nmaybe.yml\toptional\n# comment\n"
    )
    (repo / "docker-compose.yml").write_text("services: {}\n")
    # The manager's release-verifier section, its keyring emptied like the library's, a stale pin.
    manager_keyring = re.sub(
        r"(<<'OT_RELEASE_KEYRING'\n).*?(^OT_RELEASE_KEYRING\n)",
        r"\1\2",
        extract_function(MANAGER, "ot_release_keyring"),
        flags=re.DOTALL | re.MULTILINE,
    )
    (repo / "opentranscribe.sh").write_text(
        "#!/bin/bash\n"
        + manager_keyring
        + 'OT_RELEASE_VERIFY_SHA256="stale"\n'
        + extract_function(MANAGER, "ot_verifier_digest")
    )
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
    }
    for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"], ["tag", TAG]):
        assert _sh(["git", "-C", str(repo), *cmd], env=env).returncode == 0
    return repo


def tool(repo: Path, name: str, *args: str, env: dict[str, str] | None = None):
    """Run a release script in the scratch repo with the fake cosign first on PATH."""
    fake_env = json.loads((repo.parent / "fake-cosign-env.json").read_text())
    full = {
        "PATH": f"{repo.parent / 'fake-bin'}:{os.environ['PATH']}",
        "HOME": str(repo.parent),
        "TMPDIR": str(repo.parent),
        **fake_env,
        **(env or {}),
    }
    return _sh([str(repo / "scripts" / "release" / name), *args], env=full)


def signing_env(key: Path, **extra: str) -> dict[str, str]:
    """The one private-key variable pair, for images and for the release file list."""
    return {"COSIGN_KEY": str(key), "COSIGN_PASSWORD": "pw", **extra}


def test_sign_artifacts_requires_a_key_and_a_keyring(scratch_repo, tmp_path):
    proc = tool(scratch_repo, "sign-artifacts.sh", TAG)
    assert proc.returncode == 3 and "keyring is empty" in proc.stderr
    _, pub = new_key(tmp_path, "k")
    assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 0
    proc = tool(scratch_repo, "sign-artifacts.sh", TAG)
    assert proc.returncode == 3 and "COSIGN_KEY is not set" in proc.stderr
    assert "RELEASE_SIGNING" not in proc.stderr  # one variable pair, no second name for the key


def test_dry_run_needs_no_key_and_writes_nothing(scratch_repo, tmp_path):
    _, pub = new_key(tmp_path, "k")
    tool(scratch_repo, "signing-keys.sh", "add-public", str(pub))
    proc = tool(scratch_repo, "sign-artifacts.sh", TAG, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert (
        "would sign 3 file hashes" in proc.stderr
    )  # manifest + compose + opentranscribe.sh; optional absent
    assert not (scratch_repo / ".release").exists()


def test_sign_artifacts_signs_with_cosign_and_the_verifier_accepts_it(scratch_repo, tmp_path):
    key, pub = cosign_key(tmp_path, "k")
    assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 0
    out = tmp_path / "out"
    proc = tool(scratch_repo, "sign-artifacts.sh", TAG, "--out", str(out), env=signing_env(key))
    assert proc.returncode == 0, proc.stderr
    sums = (out / "release-artifacts.sums").read_text().splitlines()
    assert sums[0] == f"# opentranscribe-release-sums v1 {TAG}"
    assert f"{sha(b'services: {}' + b'\n')}  docker-compose.yml" in sums
    assert not any("maybe.yml" in line for line in sums)  # optional and absent at the tag
    assert [p.name for p in out.iterdir()] == [
        "release-artifacts.sums",
        "release-artifacts.sums.sig",
    ]
    # Every cosign call is the pinned cosign with the default signing config (Rekor): the key, a
    # bundle (cosign v3 refuses --output-signature alone), no signing-config override, no tlog opt-out.
    calls = read_cosign_calls(tmp_path / "cosign.log")
    blob = [c for c in calls if c[0] == "sign-blob"]
    assert len(blob) == 1
    assert blob[0][blob[0].index("--key") + 1] == str(key)
    assert "--bundle" in blob[0] and "--yes" in blob[0]
    assert not [
        a for a in blob[0] if "signing-config" in a or "tlog" in a or "output-signature" in a
    ]
    assert all(c[0] in {"version", "public-key", "sign-blob"} for c in calls), calls
    # An independent check through the shipped verifier, against the scratch repo's own keyring.
    check = _sh(
        [
            "bash",
            "-c",
            f"set -u; source {scratch_repo}/scripts/lib/release-verify.sh; "
            f"d=$(mktemp -d); release_signing_split_keyring $d >/dev/null; cp {out}/release-artifacts.sums.sig $d/sums.sig; "
            f"release_signing_any_signature_valid $d {out}/release-artifacts.sums && echo VERIFIED",
        ],
    )
    assert "VERIFIED" in check.stdout, check.stderr
    verify = _sh(
        [
            "openssl",
            "dgst",
            "-sha256",
            "-verify",
            str(pub),
            "-signature",
            str(out / "release-artifacts.sums.sig"),
            str(out / "release-artifacts.sums"),
        ]
    )
    assert verify.stdout.strip() == "Verified OK"


def test_the_signing_key_may_be_any_key_of_the_keyring_during_a_rotation(scratch_repo, tmp_path):
    """Publish signs with the one key in COSIGN_KEY; it need not be cosign.pub, only be in the keyring."""
    old_key, old_pub = cosign_key(tmp_path, "old")
    new_key_file, new_pub = cosign_key(tmp_path, "new")
    for pub in (old_pub, new_pub):
        assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 0
    for name, key in (("old", old_key), ("new", new_key_file)):
        out = tmp_path / f"out-{name}"
        proc = tool(scratch_repo, "sign-artifacts.sh", TAG, "--out", str(out), env=signing_env(key))
        assert proc.returncode == 0, proc.stderr
        assert (out / "release-artifacts.sums.sig").is_file()
        assert not (out / "release-artifacts.sums.sig2").exists()


def test_the_cosign_that_signs_the_release_must_be_the_pinned_one(scratch_repo, tmp_path):
    key, pub = cosign_key(tmp_path, "k")
    tool(scratch_repo, "signing-keys.sh", "add-public", str(pub))
    proc = tool(
        scratch_repo,
        "sign-artifacts.sh",
        TAG,
        "--out",
        str(tmp_path / "o"),
        env=signing_env(key, FAKE_COSIGN_VERSION="v2.2.0"),
    )
    assert proc.returncode == 3 and "pinned release" in proc.stderr
    assert not [c for c in read_cosign_calls(tmp_path / "cosign.log") if c[0] == "sign-blob"]


@pytest.mark.parametrize(
    "problem", ["world_readable", "not_in_keyring", "inside_repo", "no_password"]
)
def test_sign_artifacts_refuses_an_unsafe_or_unlisted_key(scratch_repo, tmp_path, problem):
    key, pub = cosign_key(tmp_path, "k")
    other, _ = cosign_key(tmp_path, "other")
    assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 0
    use, env = key, signing_env(key)
    if problem == "world_readable":
        key.chmod(0o644)
    elif problem == "not_in_keyring":
        use = other
    elif problem == "inside_repo":
        use = scratch_repo / "leaked.key"
        shutil.copy(key, use)
        use.chmod(0o600)
    env = signing_env(use)
    if problem == "no_password":
        del env["COSIGN_PASSWORD"]
    proc = tool(scratch_repo, "sign-artifacts.sh", TAG, "--out", str(tmp_path / "o"), env=env)
    assert proc.returncode == 3, proc.stderr
    assert not (tmp_path / "o" / "release-artifacts.sums.sig").exists()
    assert not [c for c in read_cosign_calls(tmp_path / "cosign.log") if c[0] == "sign-blob"]


def test_sign_artifacts_fails_when_a_required_path_is_missing_at_the_tag(scratch_repo, tmp_path):
    key, pub = cosign_key(tmp_path, "k")
    tool(scratch_repo, "signing-keys.sh", "add-public", str(pub))
    (scratch_repo / "release-manifest.txt").write_text("docker-compose.yml\nnot-there.sh\n")
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
    }
    for cmd in (["add", "-A"], ["commit", "-q", "-m", "y"], ["tag", "v9.9.10"]):
        assert _sh(["git", "-C", str(scratch_repo), *cmd], env=env).returncode == 0
    proc = tool(
        scratch_repo,
        "sign-artifacts.sh",
        "v9.9.10",
        "--out",
        str(tmp_path / "o"),
        env=signing_env(key),
    )
    assert proc.returncode == 1 and "not-there.sh" in proc.stderr


def test_keyring_tool_keeps_installer_in_step_and_check_flags_drift(scratch_repo, tmp_path):
    assert tool(scratch_repo, "signing-keys.sh", "check").returncode == 1  # empty keyring
    _, pub = new_key(tmp_path, "k")
    assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 0
    assert (
        tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 1
    )  # duplicate
    assert tool(scratch_repo, "signing-keys.sh", "check").returncode == 0
    installer = scratch_repo / "setup-opentranscribe.sh"
    lines = installer.read_text().splitlines()
    lines.insert(2, "echo drift")  # between the BEGIN and END markers
    installer.write_text("\n".join(lines) + "\n")
    lib = scratch_repo / "scripts" / "lib" / "release-verify.sh"
    lib.write_text(lib.read_text() + "\n# changed without sync\n")
    assert tool(scratch_repo, "signing-keys.sh", "check").returncode == 1
    assert tool(scratch_repo, "signing-keys.sh", "sync").returncode == 0
    assert tool(scratch_repo, "signing-keys.sh", "check").returncode == 0
    # The manager's pin follows the library: the changed library is stamped, and a stale pin fails check.
    manager = scratch_repo / "opentranscribe.sh"
    stamped = re.search(r'^OT_RELEASE_VERIFY_SHA256="([0-9a-f]{64})"$', manager.read_text(), re.M)
    assert stamped, manager.read_text()
    assert pub.read_text().strip().splitlines()[1] in manager.read_text()
    manager.write_text(manager.read_text().replace(stamped.group(1), "0" * 64))
    proc = tool(scratch_repo, "signing-keys.sh", "check")
    assert proc.returncode == 1 and "OT_RELEASE_VERIFY_SHA256" in proc.stderr
    assert tool(scratch_repo, "signing-keys.sh", "sync").returncode == 0
    assert stamped.group(1) in manager.read_text()
    fp = tool(scratch_repo, "signing-keys.sh", "list").stdout.strip()
    assert tool(scratch_repo, "signing-keys.sh", "remove", fp).returncode == 0
    assert tool(scratch_repo, "signing-keys.sh", "list").stdout.strip() == ""


def test_the_repo_ships_no_private_key_and_a_manifest_entry_for_the_verifier():
    tracked = _sh(["git", "-C", str(REPO_ROOT), "ls-files"]).stdout.splitlines()
    assert not [f for f in tracked if f.endswith((".key", ".p8"))]
    manifest = (REPO_ROOT / "release-manifest.txt").read_text()
    assert "scripts/lib/release-verify.sh\texec" in manifest


# --- 95-finish.sh's signing block ------------------------------------------------------------------


def run_finish_block(tmp_path: Path, stub_body: str):
    """Run the real ``release-signing`` block of 95-finish.sh against a stub ``sign-artifacts.sh``."""
    block = _sh(
        [
            "sed",
            "-n",
            "/^# --- BEGIN release-signing ---$/,/^# --- END release-signing ---$/p",
            str(RELEASE_DIR / "95-finish.sh"),
        ]
    ).stdout
    assert block.strip(), "release-signing block not found in 95-finish.sh"
    stub_dir = tmp_path / "stage"
    stub_dir.mkdir()
    stub = stub_dir / "sign-artifacts.sh"
    stub.write_text(f"#!/bin/bash\n{stub_body}\n")
    stub.chmod(0o755)
    log = tmp_path / "log"
    script = (
        f"SCRIPT_DIR={stub_dir}; VERSION={TAG}; RED=''; NC=''; assets=(sbom)\n"
        f'record() {{ echo "record $*" >> {log}; }}\n'
        f'fail_out() {{ echo "fail_out $1" >> {log}; exit "$1"; }}\n'
        f"{block}\n"
        f'echo "assets=${{assets[*]}}" >> {log}\n'
    )
    proc = _sh(["bash", "-c", script])
    return proc, log.read_text()


def test_finish_signs_and_attaches_the_signature_assets(tmp_path):
    proc, log = run_finish_block(
        tmp_path, "echo /x/release-artifacts.sums; echo /x/release-artifacts.sums.sig"
    )
    assert proc.returncode == 0, proc.stderr
    assert "record release-signing-key-configured pass" in log
    assert "record release-artifacts-signed pass" in log
    assert "assets=sbom /x/release-artifacts.sums /x/release-artifacts.sums.sig" in log


def test_finish_fails_closed_without_a_usable_key(tmp_path):
    proc, log = run_finish_block(tmp_path, "echo 'COSIGN_KEY is not set' >&2; exit 3")
    assert proc.returncode == 1
    assert "record release-signing-key-configured fail" in log
    assert "record release-artifacts-signed not-measured" in log
    assert "assets=" not in log  # never reached the release creation


def test_finish_fails_when_signing_itself_fails(tmp_path):
    proc, log = run_finish_block(tmp_path, "exit 1")
    assert proc.returncode == 1
    assert "record release-artifacts-signed fail" in log


# --- security/keys is the single source of the embedded keyring -----------------------------------


def _fingerprints(pem_text: str) -> list[str]:
    """SHA-256 of each public key's DER, for every PEM block in ``pem_text``."""
    blocks = re.findall(
        r"-----BEGIN PUBLIC KEY-----.*?-----END PUBLIC KEY-----", pem_text, flags=re.DOTALL
    )
    out = []
    for block in blocks:
        der = subprocess.run(
            ["openssl", "pkey", "-pubin", "-outform", "DER"],
            input=block.encode(),
            capture_output=True,
            check=True,
        ).stdout
        out.append(hashlib.sha256(der).hexdigest())
    return sorted(out)


def _embedded_fingerprints(lib_text: str) -> list[str]:
    heredoc = re.search(
        r"<<'OT_RELEASE_KEYRING'\n(.*?)OT_RELEASE_KEYRING\n", lib_text, flags=re.DOTALL
    )
    assert heredoc, "keyring heredoc not found in the verifier library"
    return _fingerprints(heredoc.group(1))


def test_the_embedded_keyring_matches_security_keys():
    """The shipped verifier holds exactly the keys committed in security/keys/*.pub (cosign.pub is the shared one)."""
    keys_dir = REPO_ROOT / "security" / "keys"
    committed = (
        _fingerprints("\n".join(p.read_text() for p in sorted(keys_dir.glob("*.pub"))))
        if keys_dir.is_dir()
        else []
    )
    assert _embedded_fingerprints(LIB.read_text()) == committed, (
        "the keyring embedded in scripts/lib/release-verify.sh differs from security/keys/*.pub; "
        "run scripts/release/signing-keys.sh sync and commit"
    )


def test_add_public_writes_security_keys_and_the_embedded_keyring_follows(scratch_repo, tmp_path):
    _, pub1 = new_key(tmp_path, "k1")
    _, pub2 = new_key(tmp_path, "k2")
    assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub1)).returncode == 0
    assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub2)).returncode == 0
    names = sorted(p.name for p in (scratch_repo / "security" / "keys").glob("*.pub"))
    assert names[0] == "cosign.pub" and len(names) == 2 and names[1].startswith("release-")
    lib = (scratch_repo / "scripts" / "lib" / "release-verify.sh").read_text()
    assert _embedded_fingerprints(lib) == _fingerprints(pub1.read_text() + pub2.read_text())
    assert tool(scratch_repo, "signing-keys.sh", "check").returncode == 0
    fp = _fingerprints(pub2.read_text())[0]
    assert tool(scratch_repo, "signing-keys.sh", "remove", fp).returncode == 0
    assert [p.name for p in (scratch_repo / "security" / "keys").glob("*.pub")] == ["cosign.pub"]
    assert tool(scratch_repo, "signing-keys.sh", "check").returncode == 0


def test_a_finished_rotation_leaves_the_new_key_as_cosign_pub(scratch_repo, tmp_path):
    """Retiring the old key (cosign.pub) renames the survivor, so `cosign.pub` stays the file to verify with."""
    _, old_pub = new_key(tmp_path, "old")
    _, new_pub = new_key(tmp_path, "new")
    for pub in (old_pub, new_pub):
        assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 0
    keys = scratch_repo / "security" / "keys"
    # Image verification reads the very same directory the embedded update keyring is generated from.
    listed = _sh(
        ["bash", "-c", "source scripts/lib/image-signing.sh; imgsign_keyring_files"],
        cwd=scratch_repo,
    ).stdout.splitlines()
    assert sorted(listed) == sorted(str(p) for p in keys.glob("*.pub")) and len(listed) == 2
    assert (
        tool(
            scratch_repo, "signing-keys.sh", "remove", _fingerprints(old_pub.read_text())[0]
        ).returncode
        == 0
    )
    assert [p.name for p in keys.glob("*.pub")] == ["cosign.pub"]
    assert _fingerprints((keys / "cosign.pub").read_text()) == _fingerprints(new_pub.read_text())
    assert tool(scratch_repo, "signing-keys.sh", "check").returncode == 0


def test_check_fails_when_the_embedded_keys_drift_from_security_keys(scratch_repo, tmp_path):
    _, pub = new_key(tmp_path, "k")
    keys = scratch_repo / "security" / "keys"
    keys.mkdir(parents=True)
    (keys / "cosign.pub").write_text(
        pub.read_text()
    )  # committed key, not yet embedded (what a merge brings in)
    proc = tool(scratch_repo, "signing-keys.sh", "check")
    assert proc.returncode == 1 and "differ from security/keys" in proc.stderr
    assert tool(scratch_repo, "signing-keys.sh", "sync").returncode == 0
    assert tool(scratch_repo, "signing-keys.sh", "check").returncode == 0
    (keys / "cosign.pub").unlink()  # key removed from the source without a sync
    assert tool(scratch_repo, "signing-keys.sh", "check").returncode == 1
