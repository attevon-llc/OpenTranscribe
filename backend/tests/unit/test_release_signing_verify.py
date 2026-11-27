"""Signed update downloads: the verifier the installer/updater run, and the release-side signing tools.

Design: docs/design/update_signing_plan.md. Every test generates its own throwaway ECDSA P-256 key
with openssl inside the test; the repo ships no private key and its embedded keyring is empty until
the owner adds the real public key, so the verifier tests redefine ``release_signing_keyring``
after sourcing the real library. Nothing here touches the network: a ``curl`` stub on PATH serves a
local directory as both the release assets and the raw files.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import textwrap
from pathlib import Path

import pytest

from tests.unit._shell_extract import INSTALLER
from tests.unit._shell_extract import MANAGER
from tests.unit._shell_extract import REPO_ROOT
from tests.unit._shell_extract import extract_function
from tests.unit._shell_extract import extract_release_verify_block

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
# Serves $STUB_ROOT: release assets from assets/, raw files from files/<path>.
url="" out=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    http*) url="$1" ;;
  esac
  shift
done
case "$url" in
  */release-artifacts.sums*) src="$STUB_ROOT/assets/${url##*/}" ;;
  *) src="$STUB_ROOT/files/$(printf '%s' "$url" | sed -E 's#^https://[^/]+/[^/]+/[^/]+/[^/]+/##')" ;;
esac
[ -f "$src" ] || exit 22
cp "$src" "$out"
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

    def publish(self, tag: str, entries: dict[str, str], keys: list[Path]) -> Path:
        """Write the sums for ``entries`` (path -> content) and sign with each key (sig, sig2)."""
        sums = self.root / "assets" / "release-artifacts.sums"
        lines = [f"# opentranscribe-release-sums v1 {tag}"]
        lines += [f"{sha(c.encode())}  {p}" for p, c in entries.items()]
        sums.write_text("\n".join(lines) + "\n")
        for stale in self.root.glob("assets/release-artifacts.sums.sig*"):
            stale.unlink()
        for key, suffix in zip(keys, [".sig", ".sig2"], strict=False):
            sign(key, sums, self.root / "assets" / f"release-artifacts.sums{suffix}")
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
    srv.publish(TAG, entries, [key1])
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
    srv.publish(TAG, entries, [key1])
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
    srv.publish(TAG, entries, [other])
    proc = run_lib(tmp, srv, [pub1], f"release_signing_begin {TAG}")
    assert proc.returncode != 0
    assert "INVALID" in proc.stderr


def test_modified_sums_after_signing_is_rejected(world):
    tmp, srv, key1, pub1, entries = world
    sums = srv.publish(TAG, entries, [key1])
    sums.write_text(sums.read_text().replace(sha(b"services: {}\n"), sha(b"evil\n")))
    proc = run_lib(tmp, srv, [pub1], f"release_signing_begin {TAG}")
    assert proc.returncode != 0 and "INVALID" in proc.stderr


def test_missing_signature_assets_fail_closed(world):
    tmp, srv, key1, pub1, entries = world
    proc = run_lib(tmp, srv, [pub1], f"release_signing_begin {TAG}")
    assert proc.returncode != 0
    assert "No signed release metadata" in proc.stderr
    assert "OPENTRANSCRIBE_ALLOW_UNSIGNED" in proc.stderr  # the documented way out is named


def test_sums_signed_for_another_release_are_not_replayable(world):
    tmp, srv, key1, pub1, entries = world
    srv.publish("v1.0.0", entries, [key1])
    proc = run_lib(tmp, srv, [pub1], f"release_signing_begin {TAG}")
    assert proc.returncode != 0 and "does not describe" in proc.stderr


def test_empty_keyring_fails_closed(world):
    tmp, srv, key1, _pub1, entries = world
    srv.publish(TAG, entries, [key1])
    proc = run_lib(tmp, srv, [], f"release_signing_begin {TAG}")
    assert proc.returncode != 0 and "embeds no release signing key" in proc.stderr


def test_override_skips_verification_and_says_so(world):
    tmp, srv, _key1, pub1, _entries = world  # nothing published at all
    proc = run_lib(
        tmp,
        srv,
        [pub1],
        f'release_signing_begin {TAG} && echo "MODE=$RELEASE_SIGNING_MODE"',
        env={"OPENTRANSCRIBE_ALLOW_UNSIGNED": "true"},
    )
    assert proc.returncode == 0 and "MODE=unsigned" in proc.stdout
    assert "NOT being verified" in proc.stderr


def test_two_key_rotation_window(world):
    """Release signed by both keys verifies under an old keyring (key 1 only) and a new one (key 2 only)."""
    tmp, srv, key1, pub1, entries = world
    key2, pub2 = new_key(tmp, "k2")
    srv.publish(TAG, entries, [key1, key2])
    for ring in ([pub1], [pub2], [pub1, pub2]):
        proc = run_lib(tmp, srv, ring, f"release_signing_begin {TAG}")
        assert proc.returncode == 0, proc.stdout + proc.stderr
    # After the window: a release signed ONLY by key 2 no longer verifies on an old (key 1) keyring.
    srv.publish(TAG, entries, [key2])
    assert run_lib(tmp, srv, [pub1], f"release_signing_begin {TAG}").returncode != 0
    assert run_lib(tmp, srv, [pub2], f"release_signing_begin {TAG}").returncode == 0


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
    srv.publish(TAG, entries, [key1])
    proc, install = run_update(tmp, srv, [pub1])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (install / "docker-compose.yml").read_text() == entries["docker-compose.yml"]


def test_update_full_refuses_a_tampered_artifact_and_keeps_the_old_file(world):
    tmp, srv, key1, pub1, entries = world
    srv.publish(TAG, entries, [key1])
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
    signed = {k: v for k, v in entries.items()}
    signed["release-manifest.txt"] = entries["release-manifest.txt"]
    del signed["docker-compose.yml"]  # signed list lacks a required path
    srv.publish(TAG, signed, [key1])
    proc, install = run_update(tmp, srv, [pub1])
    assert proc.returncode != 0
    assert not (install / "extra.sh").exists() and not (install / "docker-compose.yml").exists()


def test_update_full_rejects_everything_when_the_signature_is_missing(world):
    tmp, srv, _key1, pub1, _entries = world
    proc, install = run_update(tmp, srv, [pub1])
    assert proc.returncode != 0
    assert not any(install.iterdir())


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
    srv.publish(TAG, entries, [key1])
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


# --- release side: sign-artifacts.sh / signing-keys.sh in a scratch repo ---------------------------


@pytest.fixture
def scratch_repo(tmp_path: Path):
    """A tiny git repo with the real signing scripts, a tagged manifest and an empty keyring."""
    repo = tmp_path / "repo"
    (repo / "scripts" / "lib").mkdir(parents=True)
    (repo / "scripts" / "release").mkdir(parents=True)
    shutil.copy(LIB, repo / "scripts" / "lib" / "release-verify.sh")
    for name in ("signing-lib.sh", "signing-keys.sh", "sign-artifacts.sh"):
        shutil.copy(RELEASE_DIR / name, repo / "scripts" / "release" / name)
    marker = extract_release_verify_block(INSTALLER).splitlines()
    (repo / "setup-opentranscribe.sh").write_text(f"#!/bin/bash\n{marker[0]}\n{marker[-1]}\n")
    # empty keyring, like the shipped tree
    assert LIB.read_text().count("<<'OT_RELEASE_KEYRING'\nOT_RELEASE_KEYRING\n") == 1
    (repo / "release-manifest.txt").write_text(
        "docker-compose.yml\nopentranscribe.sh\texec\nmaybe.yml\toptional\n# comment\n"
    )
    (repo / "docker-compose.yml").write_text("services: {}\n")
    (repo / "opentranscribe.sh").write_text("#!/bin/bash\n")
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
    full = {
        "PATH": os.environ["PATH"],
        "HOME": str(repo.parent),
        "TMPDIR": str(repo.parent),
        **(env or {}),
    }
    return _sh([str(repo / "scripts" / "release" / name), *args], env=full)


def test_sign_artifacts_requires_a_key_and_a_keyring(scratch_repo, tmp_path):
    proc = tool(scratch_repo, "sign-artifacts.sh", TAG)
    assert proc.returncode == 3 and "keyring is empty" in proc.stderr
    _, pub = new_key(tmp_path, "k")
    assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 0
    proc = tool(scratch_repo, "sign-artifacts.sh", TAG)
    assert proc.returncode == 3 and "RELEASE_SIGNING_KEY_FILE is not set" in proc.stderr


def test_dry_run_needs_no_key_and_writes_nothing(scratch_repo, tmp_path):
    _, pub = new_key(tmp_path, "k")
    tool(scratch_repo, "signing-keys.sh", "add-public", str(pub))
    proc = tool(scratch_repo, "sign-artifacts.sh", TAG, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    assert (
        "would sign 3 file hashes" in proc.stderr
    )  # manifest + compose + opentranscribe.sh; optional absent
    assert not (scratch_repo / ".release").exists()


def test_sign_artifacts_signs_what_the_verifier_accepts(scratch_repo, tmp_path):
    key, pub = new_key(tmp_path, "k")
    assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 0
    out = tmp_path / "out"
    proc = tool(
        scratch_repo,
        "sign-artifacts.sh",
        TAG,
        "--out",
        str(out),
        env={"RELEASE_SIGNING_KEY_FILE": str(key)},
    )
    assert proc.returncode == 0, proc.stderr
    sums = (out / "release-artifacts.sums").read_text().splitlines()
    assert sums[0] == f"# opentranscribe-release-sums v1 {TAG}"
    assert f"{sha(b'services: {}' + b'\n')}  docker-compose.yml" in sums
    assert not any("maybe.yml" in line for line in sums)  # optional and absent at the tag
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


def test_sign_artifacts_signs_with_the_second_key_during_rotation(scratch_repo, tmp_path):
    key1, pub1 = new_key(tmp_path, "k1")
    key2, pub2 = new_key(tmp_path, "k2")
    for pub in (pub1, pub2):
        assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 0
    out = tmp_path / "out"
    proc = tool(
        scratch_repo,
        "sign-artifacts.sh",
        TAG,
        "--out",
        str(out),
        env={"RELEASE_SIGNING_KEY_FILE": str(key1), "RELEASE_SIGNING_KEY_FILE_2": str(key2)},
    )
    assert proc.returncode == 0, proc.stderr
    assert (out / "release-artifacts.sums.sig2").is_file()


@pytest.mark.parametrize("problem", ["world_readable", "not_in_keyring", "inside_repo"])
def test_sign_artifacts_refuses_an_unsafe_or_unlisted_key(scratch_repo, tmp_path, problem):
    key, pub = new_key(tmp_path, "k")
    other, _ = new_key(tmp_path, "other")
    assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 0
    use = key
    if problem == "world_readable":
        key.chmod(0o644)
    elif problem == "not_in_keyring":
        use = other
    else:
        use = scratch_repo / "leaked.key"
        shutil.copy(key, use)
        use.chmod(0o600)
    proc = tool(
        scratch_repo,
        "sign-artifacts.sh",
        TAG,
        "--out",
        str(tmp_path / "o"),
        env={"RELEASE_SIGNING_KEY_FILE": str(use)},
    )
    assert proc.returncode == 3, proc.stderr
    assert not (tmp_path / "o" / "release-artifacts.sums.sig").exists()


def test_sign_artifacts_fails_when_a_required_path_is_missing_at_the_tag(scratch_repo, tmp_path):
    key, pub = new_key(tmp_path, "k")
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
        env={"RELEASE_SIGNING_KEY_FILE": str(key)},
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
    fp = tool(scratch_repo, "signing-keys.sh", "list").stdout.strip()
    assert tool(scratch_repo, "signing-keys.sh", "remove", fp).returncode == 0
    assert tool(scratch_repo, "signing-keys.sh", "list").stdout.strip() == ""


def test_generate_writes_a_private_key_only_outside_the_repo(scratch_repo, tmp_path):
    outside = tmp_path / "secrets"
    passfile = tmp_path / "pass"
    passfile.write_text("correct horse\n")
    proc = tool(
        scratch_repo,
        "signing-keys.sh",
        "generate",
        str(outside),
        "--passphrase-file",
        str(passfile),
    )
    assert proc.returncode == 0, proc.stderr
    keys = list(outside.glob("*.key"))
    assert len(keys) == 1 and stat.S_IMODE(keys[0].stat().st_mode) == 0o600
    assert b"ENCRYPTED" in keys[0].read_bytes()
    assert (
        tool(scratch_repo, "signing-keys.sh", "generate", str(scratch_repo / "keys")).returncode
        == 2
    )
    assert not (scratch_repo / "keys").exists()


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
    proc, log = run_finish_block(tmp_path, "echo 'RELEASE_SIGNING_KEY_FILE is not set' >&2; exit 3")
    assert proc.returncode == 1
    assert "record release-signing-key-configured fail" in log
    assert "record release-artifacts-signed not-measured" in log
    assert "assets=" not in log  # never reached the release creation


def test_finish_fails_when_signing_itself_fails(tmp_path):
    proc, log = run_finish_block(tmp_path, "exit 1")
    assert proc.returncode == 1
    assert "record release-artifacts-signed fail" in log


def test_a_cosign_key_file_signs_through_cosign_and_verifies_with_openssl(scratch_repo, tmp_path):
    """Wiring for the shared owner key: cosign keyed signatures are DER ECDSA/SHA-256 (base64 on disk).

    A stub ``cosign`` stands in for the binary (none is installed in the unit env), so this pins our
    calls and the base64 decoding, not cosign's own behaviour: a real-cosign check is a pending wave step.
    """
    real_key, pub = new_key(tmp_path, "shared")
    cosign_key = tmp_path / "cosign.key"
    cosign_key.write_text(f"-----BEGIN ENCRYPTED SIGSTORE PRIVATE KEY-----\n{real_key}\n")
    cosign_key.chmod(0o600)
    bindir = tmp_path / "cbin"
    bindir.mkdir()
    stub = bindir / "cosign"
    stub.write_text(
        "#!/bin/bash\n"
        'real="$(sed -n 2p "$3")"\n'  # args: <verb> --key <file> ...
        'if [ "$1" = public-key ]; then openssl pkey -in "$real" -pubout; exit; fi\n'
        'while [ $# -gt 0 ]; do case "$1" in --output-signature) out="$2"; shift ;; --yes|--key) [ "$1" = --key ] && shift ;; *) f="$1" ;; esac; shift; done\n'
        'openssl dgst -sha256 -sign "$real" "$f" | base64 > "$out"\n'
    )
    stub.chmod(0o755)
    assert tool(scratch_repo, "signing-keys.sh", "add-public", str(pub)).returncode == 0
    out = tmp_path / "out"
    proc = tool(
        scratch_repo,
        "sign-artifacts.sh",
        TAG,
        "--out",
        str(out),
        env={"RELEASE_SIGNING_KEY_FILE": str(cosign_key), "PATH": f"{bindir}:{os.environ['PATH']}"},
    )
    assert proc.returncode == 0, proc.stderr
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
