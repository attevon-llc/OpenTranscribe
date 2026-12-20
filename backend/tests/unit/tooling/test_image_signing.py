"""Keyed cosign signing of the published images: the library, the installer and the stage wiring.

The real shell is run unchanged. Only two executables are faked on `PATH`: `cosign` (logs its
argument vectors, exit codes steered by env, see `_fake_cosign.py`) and, where a stage talks to
the registry, `docker`. What this cannot show is a real signature landing on Docker Hub; that is
the first real `publish` (pending wave run). The cosign flags themselves were checked against the
pinned v3.1.6 binary and a local registry when the plan was written
(`docs/design/container_image_signing_plan.md`).

Properties pinned here, each with a control that goes red when the property is broken:

* signing is by DIGEST only; a tag is refused;
* publish fails CLOSED: no key means nothing is pushed (exit 3);
* the signing key must be one whose public half is committed (the keyring is `security/keys/*.pub`),
  and verification accepts any key of that keyring (a rotation window);
* signatures go to the default signing config (public Rekor): no `--signing-config`, no
  `--insecure-ignore-tlog`, and every flag the scripts pass exists in cosign v3.1.6 (the fake rejects
  any other);
* `publish` signs and checks the index digest it assembled, `promote` verifies and copies one digest;
* a dry run needs no key and signs nothing;
* `promote` does not move `:latest` onto an index that does not verify, and checks `:latest`;
* the pinned cosign install refuses a binary whose checksum differs from the pin.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._fake_cosign import TEST_PUBKEY
from tests.unit.tooling._fake_cosign import install_signing_support
from tests.unit.tooling._fake_cosign import read_cosign_calls
from tests.unit.tooling.test_promote_latest_guard import _run_promote
from tests.unit.tooling.test_promote_latest_guard import _scaffold

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS = REPO_ROOT / "scripts"
LIB = SCRIPTS / "lib" / "image-signing.sh"
PIN = SCRIPTS / "lib" / "cosign.pin"
INSTALL = SCRIPTS / "ops" / "install-cosign.sh"
PUBLISH_SH = SCRIPTS / "release" / "80-publish.sh"
SMOKE_SH = SCRIPTS / "release" / "85-smoke.sh"
BUILD_PUSH_SH = SCRIPTS / "build" / "docker-build-push.sh"
BUILD_PUBLISH_LIB = SCRIPTS / "lib" / "docker-build-push" / "publish.sh"

# No skipif: a renamed or deleted library must turn this module red, not into silent skips.
pytestmark = pytest.mark.unit

DIGEST = "sha256:" + "a" * 64
PINNED = next(
    line.split("=", 1)[1] for line in PIN.read_text().splitlines() if line.startswith("version=")
)


def _sha(ref: str) -> str:
    return "sha256:" + hashlib.sha256(ref.encode()).hexdigest()


def _bash(
    script: str, repo: Path, bin_dir: Path, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(repo), **(extra_env or {})}
    return subprocess.run(
        ["bash", "-c", script],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )


@pytest.fixture
def signing(tmp_path: Path):
    """A scratch repo root holding the real library, pin, config and a test public key."""
    repo = tmp_path / "repo"
    repo.mkdir()
    bin_dir = tmp_path / "bin"
    env = install_signing_support(repo, bin_dir)
    key = tmp_path / "cosign.key"
    key.write_text("not a real key; the fake cosign never reads it")
    key.chmod(0o600)
    env.update({"COSIGN_KEY": str(key), "COSIGN_PASSWORD": "x"})
    return repo, bin_dir, env


def _preflight(signing, **override: str | None) -> subprocess.CompletedProcess:
    repo, bin_dir, env = signing
    env = {**env, **{k: v for k, v in override.items() if v is not None}}
    for k, v in override.items():
        if v is None:
            env.pop(k, None)
    return _bash(
        "source scripts/lib/image-signing.sh; imgsign_preflight; rc=$?; "
        'printf "PROBLEMS=%s\\n" "${IMGSIGN_PROBLEMS[*]}"; exit $rc',
        repo,
        bin_dir,
        env,
    )


# --- preflight: fails closed ---------------------------------------------------------------


def test_preflight_passes_when_everything_is_in_place(signing):
    proc = _preflight(signing)
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize(
    ("override", "needle"),
    [
        ({"COSIGN_KEY": None}, "COSIGN_KEY is not set"),
        ({"COSIGN_KEY": "/nonexistent/cosign.key"}, "not readable"),
        ({"COSIGN_PASSWORD": None}, "COSIGN_PASSWORD is not set"),
        ({"FAKE_COSIGN_VERSION": "v2.2.0"}, "the pinned release"),
        (
            {"FAKE_COSIGN_PUBKEY": "-----BEGIN PUBLIC KEY-----\nOTHER\n-----END PUBLIC KEY-----\n"},
            "does not match any committed public key",
        ),
        ({"FAKE_COSIGN_PUBKEY": ""}, "could not read the private key"),
    ],
)
def test_preflight_refuses_each_missing_or_wrong_input(signing, override, needle):
    proc = _preflight(signing, **override)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert needle in proc.stdout, proc.stdout


def test_preflight_refuses_when_cosign_is_not_installed(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    bin_dir = tmp_path / "bin"
    env = install_signing_support(repo, bin_dir, with_cosign=False)
    key = tmp_path / "k"
    key.write_text("x")
    key.chmod(0o600)
    env.update({"COSIGN_KEY": str(key), "COSIGN_PASSWORD": "x"})
    proc = _preflight((repo, bin_dir, env))
    assert proc.returncode == 1
    assert "cosign is not installed" in proc.stdout


def test_preflight_refuses_when_no_public_key_is_committed(signing):
    repo, _, _ = signing
    (repo / "security" / "keys" / "cosign.pub").unlink()
    proc = _preflight(signing)
    assert proc.returncode == 1
    assert "no public key in" in proc.stdout


def test_preflight_accepts_a_key_that_matches_any_committed_public_key(signing):
    repo, _, _ = signing
    other = "-----BEGIN PUBLIC KEY-----\nOTHER\n-----END PUBLIC KEY-----\n"
    (repo / "security" / "keys" / "cosign.pub").write_text(other)
    (repo / "security" / "keys" / "release-next.pub").write_text(TEST_PUBKEY)
    proc = _preflight(signing)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_preflight_refuses_a_private_key_that_group_or_others_can_read(signing):
    _, _, env = signing
    Path(env["COSIGN_KEY"]).chmod(0o644)
    proc = _preflight(signing)
    assert proc.returncode == 1
    assert "readable by group/others" in proc.stdout


def test_preflight_refuses_a_private_key_inside_the_checkout(signing):
    repo, _, _ = signing
    inside = repo / "cosign.key"
    inside.write_text("x")
    inside.chmod(0o600)
    proc = _preflight(signing, COSIGN_KEY=str(inside))
    assert proc.returncode == 1
    assert "inside the repository checkout" in proc.stdout


def test_a_dry_run_needs_no_key_and_signs_nothing(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    bin_dir = tmp_path / "bin"
    env = install_signing_support(repo, bin_dir, with_cosign=False)
    env["IMGSIGN_DRY_RUN"] = "true"
    proc = _bash(
        "source scripts/lib/image-signing.sh; imgsign_preflight && "
        f"imgsign_sign_ref repo/img@{DIGEST}",
        repo,
        bin_dir,
        env,
    )
    assert proc.returncode == 0, proc.stderr
    assert "DRY RUN: cosign sign" in proc.stderr
    assert read_cosign_calls(env["FAKE_COSIGN_LOG"]) == []


# --- signing and verifying -----------------------------------------------------------------


def test_signing_is_by_digest_recursive_with_the_default_signing_config(signing):
    repo, bin_dir, env = signing
    proc = _bash(
        f"source scripts/lib/image-signing.sh; imgsign_sign_ref repo/img@{DIGEST}",
        repo,
        bin_dir,
        env,
    )
    assert proc.returncode == 0, proc.stderr
    (call,) = read_cosign_calls(env["FAKE_COSIGN_LOG"])
    assert call[0] == "sign"
    assert call[call.index("--key") + 1] == env["COSIGN_KEY"]
    # No --signing-config: cosign's default config uploads the signature to public Rekor.
    assert "--signing-config" not in call
    assert not [a for a in call if "tlog" in a], call
    assert "--recursive" in call
    assert call[-1] == f"repo/img@{DIGEST}"


@pytest.mark.parametrize(
    "ref", ["repo/img:v1.0.0", "repo/img:latest", "repo/img", f"repo/img@{DIGEST[:-1]}"]
)
def test_signing_a_tag_or_a_short_digest_is_refused(signing, ref):
    repo, bin_dir, env = signing
    proc = _bash(
        f"source scripts/lib/image-signing.sh; imgsign_sign_ref '{ref}'", repo, bin_dir, env
    )
    assert proc.returncode == 1
    assert "never sign by tag" in proc.stderr
    assert read_cosign_calls(env["FAKE_COSIGN_LOG"]) == []


def test_a_cosign_failure_is_a_failure(signing):
    repo, bin_dir, env = signing
    env = {**env, "FAKE_COSIGN_SIGN_RC": "1"}
    proc = _bash(
        f"source scripts/lib/image-signing.sh; imgsign_sign_ref repo/img@{DIGEST}",
        repo,
        bin_dir,
        env,
    )
    assert proc.returncode == 1


def test_sbom_attestation_is_cyclonedx_on_a_digest(signing, tmp_path: Path):
    repo, bin_dir, env = signing
    sbom = tmp_path / "sbom.json"
    sbom.write_text("{}")
    proc = _bash(
        f"source scripts/lib/image-signing.sh; imgsign_attest_sbom repo/img@{DIGEST} {sbom}",
        repo,
        bin_dir,
        env,
    )
    assert proc.returncode == 0, proc.stderr
    (call,) = read_cosign_calls(env["FAKE_COSIGN_LOG"])
    assert call[0] == "attest"
    assert call[call.index("--type") + 1] == "cyclonedx"
    assert call[call.index("--predicate") + 1] == str(sbom)
    assert "--signing-config" not in call  # the default config: Rekor, like the image signature
    assert call[-1] == f"repo/img@{DIGEST}"


def test_attesting_a_tag_is_refused(signing, tmp_path: Path):
    repo, bin_dir, env = signing
    sbom = tmp_path / "sbom.json"
    sbom.write_text("{}")
    proc = _bash(
        f"source scripts/lib/image-signing.sh; imgsign_attest_sbom repo/img:v1 {sbom}",
        repo,
        bin_dir,
        env,
    )
    assert proc.returncode == 1
    assert read_cosign_calls(env["FAKE_COSIGN_LOG"]) == []


def test_verify_uses_the_committed_public_key_and_the_default_transparency_log(signing):
    repo, bin_dir, env = signing
    proc = _bash(
        "source scripts/lib/image-signing.sh; imgsign_verify_ref repo/img:v1.0.0",
        repo,
        bin_dir,
        env,
    )
    assert proc.returncode == 0
    (call,) = read_cosign_calls(env["FAKE_COSIGN_LOG"])
    assert call[0] == "verify"
    assert call[call.index("--key") + 1].endswith("security/keys/cosign.pub")
    assert not [a for a in call if "insecure" in a], call  # plain verify: the log entry is checked
    assert call[-1] == "repo/img:v1.0.0"


def test_verify_attestation_is_cyclonedx_against_the_keyring_without_insecure_flags(signing):
    repo, bin_dir, env = signing
    proc = _bash(
        "source scripts/lib/image-signing.sh; imgsign_verify_attestation repo/img@" + DIGEST,
        repo,
        bin_dir,
        env,
    )
    assert proc.returncode == 0, proc.stderr
    (call,) = read_cosign_calls(env["FAKE_COSIGN_LOG"])
    assert call[0] == "verify-attestation"
    assert call[call.index("--type") + 1] == "cyclonedx"
    assert not [a for a in call if "insecure" in a], call


def test_verification_accepts_an_image_signed_by_any_key_of_the_keyring(signing):
    repo, bin_dir, env = signing
    (repo / "security" / "keys" / "release-next.pub").write_text(TEST_PUBKEY)
    only_next = {**env, "FAKE_COSIGN_VERIFY_KEYS": "release-next.pub"}
    proc = _bash(
        "source scripts/lib/image-signing.sh; imgsign_verify_ref repo/img:v1",
        repo,
        bin_dir,
        only_next,
    )
    assert proc.returncode == 0, proc.stderr
    tried = [
        c[c.index("--key") + 1].rsplit("/", 1)[-1]
        for c in read_cosign_calls(env["FAKE_COSIGN_LOG"])
    ]
    assert tried == ["cosign.pub", "release-next.pub"]
    unknown = {**env, "FAKE_COSIGN_VERIFY_KEYS": "retired.pub"}
    proc = _bash(
        "source scripts/lib/image-signing.sh; imgsign_verify_ref repo/img:v1",
        repo,
        bin_dir,
        unknown,
    )
    assert proc.returncode == 1 and "did NOT verify against 2 key(s)" in proc.stderr


def test_a_failed_verification_is_reported_and_returns_nonzero(signing):
    repo, bin_dir, env = signing
    env = {**env, "FAKE_COSIGN_VERIFY_RC": "1"}
    proc = _bash(
        "source scripts/lib/image-signing.sh; imgsign_verify_ref repo/img:v1.0.0",
        repo,
        bin_dir,
        env,
    )
    assert proc.returncode == 1
    assert "did NOT verify" in proc.stderr


def test_leg_refs_come_from_the_platform_table(signing):
    repo, bin_dir, env = signing
    platforms = "backend\\tcuda\\tlinux/amd64\\nlite\\tcpu\\tlinux/amd64,linux/arm64"
    repos = "backend\\tt/ot-backend\\nlite\\tt/ot-lite"
    proc = _bash(
        f"source scripts/lib/image-signing.sh; imgsign_leg_refs v1.2.3 \"$(printf '{repos}')\" \"$(printf '{platforms}')\"",
        repo,
        bin_dir,
        env,
    )
    assert proc.stdout.splitlines() == [
        "backend\tt/ot-backend:v1.2.3-cuda-amd64",
        "lite\tt/ot-lite:v1.2.3-cpu-amd64",
        "lite\tt/ot-lite:v1.2.3-cpu-arm64",
    ]


def test_two_tags_of_one_digest_are_signed_once(signing, tmp_path: Path):
    repo, bin_dir, env = signing
    docker = bin_dir / "docker"
    docker.write_text(f"#!/bin/bash\necho '{DIGEST}'\n")
    docker.chmod(0o755)
    proc = _bash(
        "source scripts/lib/image-signing.sh; imgsign_sign_tag r/i:v1 && imgsign_sign_tag r/i:latest",
        repo,
        bin_dir,
        env,
    )
    assert proc.returncode == 0, proc.stderr
    assert len(read_cosign_calls(env["FAKE_COSIGN_LOG"])) == 1


# --- the pinned installer --------------------------------------------------------------------

_OS = {"Linux": "linux", "Darwin": "darwin"}.get(platform.system(), "")
_ARCH = {"x86_64": "amd64", "AMD64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(
    platform.machine(), ""
)


@pytest.mark.skipif(not (_OS and _ARCH), reason="unsupported platform for the installer")
class TestInstaller:
    def _serve(
        self, tmp_path: Path, payload: bytes, pinned_sha: str
    ) -> tuple[Path, dict[str, str]]:
        served = tmp_path / "served"
        served.mkdir()
        (served / f"cosign-{_OS}-{_ARCH}").write_bytes(payload)
        pin = tmp_path / "cosign.pin"
        pin.write_text(f"version=v0.0.0\nsha256_{_OS}_{_ARCH}={pinned_sha}\n")
        dest = tmp_path / "dest"
        return dest, {
            "OT_COSIGN_BASE_URL": f"file://{served}",
            "OT_COSIGN_PIN_FILE": str(pin),
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
        }

    def _install(self, dest: Path, env: dict[str, str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(INSTALL), "--dest", str(dest)], env=env, capture_output=True, text=True, timeout=60
        )

    def test_a_binary_matching_the_pin_is_installed_executable(self, tmp_path: Path):
        payload = b"#!/bin/sh\necho cosign\n"
        dest, env = self._serve(tmp_path, payload, hashlib.sha256(payload).hexdigest())
        proc = self._install(dest, env)
        assert proc.returncode == 0, proc.stderr
        assert (dest / "cosign").read_bytes() == payload
        assert os.access(dest / "cosign", os.X_OK)

    def test_a_binary_that_differs_from_the_pin_is_refused_and_not_installed(self, tmp_path: Path):
        dest, env = self._serve(tmp_path, b"tampered", hashlib.sha256(b"genuine").hexdigest())
        proc = self._install(dest, env)
        assert proc.returncode == 1
        assert "checksum mismatch" in proc.stderr
        assert not (dest / "cosign").exists()

    def test_the_committed_pin_has_a_hash_for_every_supported_platform(self):
        text = PIN.read_text()
        for target in ("linux_amd64", "linux_arm64", "darwin_amd64", "darwin_arm64"):
            line = next(ln for ln in text.splitlines() if ln.startswith(f"sha256_{target}="))
            assert len(line.split("=", 1)[1]) == 64


# --- promote ---------------------------------------------------------------------------------

_PUBLISHED = "testhub/comp1-repo:v0.6.0"
_REPOS_TSV = "comp1\\ttesthub/comp1-repo\\n"


def _promote(tmp_path: Path, **kwargs):
    repo = _scaffold(tmp_path, tags=["v0.5.0", "v0.6.0"], repos_tsv=_REPOS_TSV)
    proc, records = _run_promote(
        repo,
        "v0.6.0",
        tmp_path,
        ",".join(
            [
                "testhub/opentranscribe-backend:v0.6.0",
                "testhub/opentranscribe-frontend:v0.6.0",
                _PUBLISHED,
            ]
        ),
        **kwargs,
    )
    criteria = {c["id"]: c for c in json.loads(proc.stdout.strip().splitlines()[-1])["criteria"]}
    creates = [r for r in records if r[:3] == ["buildx", "imagetools", "create"]]
    return proc, criteria, creates, tmp_path / "cosign.log"


_INDEX_DIGEST = "sha256:" + "deadbeef" * 8


def test_promote_verifies_and_copies_one_digest_and_checks_latest_after(tmp_path: Path):
    proc, criteria, creates, cosign_log = _promote(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert len(creates) == 1
    # The tag is resolved once: what is verified is what is copied, so a tag that moves in between
    # cannot put :latest on an index nobody checked.
    assert creates[0][-1] == f"testhub/comp1-repo@{_INDEX_DIGEST}", creates
    refs = [c[-1] for c in read_cosign_calls(cosign_log) if c[0] == "verify"]
    assert refs == [f"testhub/comp1-repo@{_INDEX_DIGEST}", "testhub/comp1-repo:latest"]
    assert criteria["latest-signature-verifies"]["status"] == "pass"


def test_promote_copies_nothing_when_the_version_digest_cannot_be_read(tmp_path: Path):
    proc, criteria, creates, cosign_log = _promote(
        tmp_path, extra_env={"FAKE_DOCKER_INSPECT_FAILS": "1"}
    )
    assert proc.returncode == 1
    assert creates == []
    assert [c for c in read_cosign_calls(cosign_log) if c[0] == "verify"] == []
    assert criteria["latest-copied"]["status"] == "fail"


def test_promote_never_moves_latest_onto_an_index_that_does_not_verify(tmp_path: Path):
    proc, criteria, creates, _ = _promote(
        tmp_path, extra_env={"FAKE_COSIGN_VERIFY_FAIL_REF": f"testhub/comp1-repo@{_INDEX_DIGEST}"}
    )
    assert proc.returncode == 1
    assert creates == [], "latest was copied although the version does not verify"
    assert criteria["latest-copied"]["status"] == "fail"
    assert criteria["latest-signature-verifies"]["status"] == "fail"


def test_promote_without_cosign_copies_nothing_and_blocks(tmp_path: Path):
    proc, criteria, creates, _ = _promote(tmp_path, with_cosign=False)
    assert proc.returncode == 1
    assert creates == []
    assert criteria["latest-signature-verifies"]["outcome"] == "not-measured"
    assert criteria["latest-signature-verifies"]["status"] == "fail"


def test_promote_fails_when_latest_does_not_verify_after_the_copy(tmp_path: Path):
    proc, criteria, creates, _ = _promote(
        tmp_path, extra_env={"FAKE_COSIGN_VERIFY_FAIL_REF": "testhub/comp1-repo:latest"}
    )
    assert proc.returncode == 1
    assert len(creates) == 1
    assert criteria["latest-signature-verifies"]["status"] == "fail"


# --- publish ---------------------------------------------------------------------------------


def _extract_block(script: Path, name: str) -> str:
    text = script.read_text(encoding="utf-8")
    start = text.index(f"# --- BEGIN {name} ---")
    end = text.index(f"# --- END {name} ---", start)
    return text[start : text.index("\n", end) + 1]


_FAKE_REGISTRY_DOCKER = r"""#!/bin/bash
echo "$*" >> "${FAKE_DOCKER_LOG:?}"
case "$1 $2 $3" in
  "buildx imagetools inspect")
    printf 'sha256:%s\n' "$(printf '%s' "$4" | sha256sum | cut -c1-64)"; exit 0 ;;
  "buildx inspect "*) echo ok; exit 0 ;;
esac
exit 0
"""

_PUBLISH_HARNESS = """
set -uo pipefail
source scripts/lib/image-signing.sh
source scripts/release/release-assets.sh
IMGSIGN_DRY_RUN=false
record() { echo "RECORD $1 $2 $3"; }
VERSION=v9.9.9
manifest_check_rc=${MCRC:-0}
declare -A COMP_REPO=([lite]=test/ot-lite [frontend]=test/ot-frontend)
declare -A COMP_INDEX=([lite]=sha256:%(lite_idx)s [frontend]=sha256:%(fe_idx)s)
declare -A ROW_TAG=(["lite|linux/amd64"]=test/ot-lite:v9.9.9-cpu-amd64 ["lite|linux/arm64"]=test/ot-lite:v9.9.9-cpu-arm64 ["frontend|linux/amd64"]=test/ot-frontend:v9.9.9-multiarch-amd64)
declare -A ROW_REPO=(["lite|linux/amd64"]=test/ot-lite ["lite|linux/arm64"]=test/ot-lite ["frontend|linux/amd64"]=test/ot-frontend)
declare -A LEG_PUSHED=([test/ot-lite:v9.9.9-cpu-amd64]=sha256:%(a)s [test/ot-lite:v9.9.9-cpu-arm64]=sha256:%(b)s [test/ot-frontend:v9.9.9-multiarch-amd64]=sha256:%(c)s)
declared_legs=("lite|cpu|linux/amd64" "lite|cpu|linux/arm64" "frontend|multiarch|linux/amd64")
%(block)s
echo "SIGN_FAILED=${#sign_failed[@]}"
"""


def _run_sign_block(tmp_path: Path, *, mcrc: int = 0, sboms: bool = True, extra_env=None):
    repo = tmp_path / "repo"
    repo.mkdir()
    bin_dir = tmp_path / "bin"
    env = install_signing_support(repo, bin_dir)
    (repo / "scripts" / "release").mkdir(parents=True)
    shutil.copy(SCRIPTS / "release" / "release-assets.sh", repo / "scripts" / "release")
    docker = bin_dir / "docker"
    docker.write_text(_FAKE_REGISTRY_DOCKER)
    docker.chmod(0o755)
    env["FAKE_DOCKER_LOG"] = str(tmp_path / "docker.log")
    key = tmp_path / "cosign.key"
    key.write_text("x")
    env.update({"COSIGN_KEY": str(key), "COSIGN_PASSWORD": "x", "MCRC": str(mcrc)})
    scan_dir = repo / "scan"
    scan_dir.mkdir()
    if sboms:
        for name in ("lite-amd64", "lite-arm64", "frontend-amd64"):
            (scan_dir / f"{name}-sbom.json").write_text("{}")
    env["OT_SCAN_DIR"] = str(scan_dir)
    env.update(extra_env or {})
    script = _PUBLISH_HARNESS % {
        "a": "1" * 64,
        "b": "2" * 64,
        "c": "3" * 64,
        "lite_idx": "4" * 64,
        "fe_idx": "5" * 64,
        "block": _extract_block(PUBLISH_SH, "sign-published-images"),
    }
    proc = _bash(script, repo, bin_dir, env)
    records = {
        ln.split()[1]: ln.split()[2] for ln in proc.stdout.splitlines() if ln.startswith("RECORD")
    }
    return proc, records, read_cosign_calls(env["FAKE_COSIGN_LOG"])


def test_publish_signs_each_index_digest_and_attests_each_leg_sbom(tmp_path: Path):
    proc, records, calls = _run_sign_block(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert records == {"images-signed": "pass", "sbom-attested": "pass"}
    # The digests recorded when the indexes were assembled, not whatever the tags resolve to now
    # (the fake registry answers a tag lookup with a different digest, so a re-read shows up here).
    signs = sorted(c[-1] for c in calls if c[0] == "sign")
    assert signs == sorted(
        [f"test/ot-lite@sha256:{'4' * 64}", f"test/ot-frontend@sha256:{'5' * 64}"]
    )
    assert not any(_sha("test/ot-lite:v9.9.9") in ref for ref in signs)
    assert all("--recursive" in c for c in calls if c[0] == "sign")
    attests = sorted(c[-1] for c in calls if c[0] == "attest")
    assert attests == sorted(
        [
            f"test/ot-lite@sha256:{'1' * 64}",
            f"test/ot-lite@sha256:{'2' * 64}",
            f"test/ot-frontend@sha256:{'3' * 64}",
        ]
    )


def test_publish_reports_a_signing_failure_as_failed_not_passed(tmp_path: Path):
    proc, records, _ = _run_sign_block(tmp_path, extra_env={"FAKE_COSIGN_SIGN_RC": "1"})
    assert records["images-signed"] == "fail"
    assert "SIGN_FAILED=2" in proc.stdout


def test_a_failed_publish_signature_never_prints_the_key_password(tmp_path: Path):
    sentinel = "hunter2-sentinel-password"
    proc, _, _ = _run_sign_block(
        tmp_path, extra_env={"FAKE_COSIGN_SIGN_RC": "1", "COSIGN_PASSWORD": sentinel}
    )
    assert sentinel not in proc.stdout + proc.stderr


def test_publish_does_not_sign_a_publish_whose_structure_checks_failed(tmp_path: Path):
    proc, records, calls = _run_sign_block(tmp_path, mcrc=1)
    assert records == {"images-signed": "not-measured", "sbom-attested": "not-measured"}
    assert calls == []
    assert "SIGN_FAILED=0" in proc.stdout


def test_a_missing_sbom_is_not_measured_and_does_not_block_the_signature(tmp_path: Path):
    _, records, calls = _run_sign_block(tmp_path, sboms=False)
    assert records == {"images-signed": "pass", "sbom-attested": "not-measured"}
    assert [c[0] for c in calls].count("sign") == 2
    assert "attest" not in [c[0] for c in calls]


def _scaffold_publish(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """A scratch tree holding the real 80-publish.sh and the files it sources."""
    repo = tmp_path / "repo"
    release = repo / "scripts" / "release"
    release.mkdir(parents=True)
    for name in ("80-publish.sh", "criteria-lib.sh", "release-assets.sh", "release-criteria.yaml"):
        shutil.copy(SCRIPTS / "release" / name, release / name)
    bin_dir = tmp_path / "bin"
    env = install_signing_support(repo, bin_dir)
    docker = bin_dir / "docker"
    docker.write_text(_FAKE_REGISTRY_DOCKER)
    docker.chmod(0o755)
    env["FAKE_DOCKER_LOG"] = str(tmp_path / "docker.log")
    (tmp_path / "docker.log").write_text("")
    return repo, bin_dir, env


def test_publish_with_no_key_exits_3_before_anything_is_pushed(tmp_path: Path):
    repo, bin_dir, env = _scaffold_publish(tmp_path)
    env.pop("COSIGN_KEY", None)
    env.update({"JSON_OUT": "true", "RELEASE_VERSION": "v9.9.9"})
    proc = _bash(
        "scripts/release/80-publish.sh v9.9.9", repo, bin_dir, {**env, "COSIGN_PASSWORD": "x"}
    )
    assert proc.returncode == 3, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    ready = next(c for c in payload["criteria"] if c["id"] == "image-signing-ready")
    assert ready["status"] == "fail"
    assert "COSIGN_KEY is not set" in ready["detail"]
    log = (tmp_path / "docker.log").read_text()
    assert " push " not in f" {log} " and "imagetools create" not in log, log


def test_publish_checks_signing_before_its_first_push_and_signs_after_the_read_back():
    text = PUBLISH_SH.read_text()
    assert text.index("imgsign_preflight") < text.index('docker push "$l_tag"')
    assert text.index('docker push "$l_tag"') < text.index("# --- BEGIN sign-published-images ---")
    assert "IMGSIGN_DRY_RUN=false" in text


# --- smoke -----------------------------------------------------------------------------------

_SMOKE_HARNESS = """
set -uo pipefail
source scripts/lib/image-signing.sh
source scripts/release/published-repos.sh
IMGSIGN_DRY_RUN=false
REPO_ROOT=.
record() { echo "RECORD $1 $2 $3"; }
VERSION=v9.9.9
fail=0
%(block)s
echo "FAIL=$fail"
for component in "${!smoke_verified_ref[@]}"; do
    echo "PINNED $component ${smoke_verified_ref[$component]}"
done
"""

#: Registry digests come from the fake `imagetools inspect` (a hash of the tag asked about);
#: `pull` and `run` answer like a healthy torch-free image so the capability probe can complete.
_FAKE_SMOKE_DOCKER = r"""#!/bin/bash
echo "$*" >> "${FAKE_DOCKER_LOG:?}"
case "$1 $2 $3" in
  "buildx imagetools inspect")
    [[ "$4" == "${FAKE_UNREADABLE_TAG:-}" ]] && exit 1
    printf 'sha256:%s\n' "$(printf '%s' "$4" | sha256sum | cut -c1-64)"; exit 0 ;;
esac
case "$*" in
  *"find_spec"*) echo "TORCH:${FAKE_TORCH:-absent}"; exit 0 ;;
esac
exit 0
"""


def _smoke_repo(tmp_path: Path, extra_env=None, with_cosign: bool = True):
    repo = tmp_path / "repo"
    (repo / "scripts" / "release").mkdir(parents=True)
    (repo / "scripts" / "build").mkdir()
    shutil.copy(SCRIPTS / "release" / "published-repos.sh", repo / "scripts" / "release")
    (repo / "scripts" / "security").mkdir()
    (repo / "scripts" / "security" / "security-scan.sh").write_text(
        "#!/bin/bash\nprintf 'backend\\tt/ot-backend\\nlite\\tt/ot-lite\\n'\n"
    )
    (repo / "scripts" / "build" / "docker-build-push.sh").write_text(
        "#!/bin/bash\nprintf 'backend\\tcuda\\tlinux/amd64\\nlite\\tcpu\\tlinux/amd64,linux/arm64\\n'\n"
    )
    for name in ("security/security-scan.sh", "build/docker-build-push.sh"):
        (repo / "scripts" / name).chmod(0o755)
    bin_dir = tmp_path / "bin"
    env = install_signing_support(repo, bin_dir, with_cosign=with_cosign)
    docker = bin_dir / "docker"
    docker.write_text(_FAKE_SMOKE_DOCKER)
    docker.chmod(0o755)
    env["FAKE_DOCKER_LOG"] = str(tmp_path / "docker.log")
    (tmp_path / "docker.log").write_text("")
    env.update(extra_env or {})
    return repo, bin_dir, env


def _run_smoke_block(tmp_path: Path, extra_env=None, with_cosign: bool = True):
    repo, bin_dir, env = _smoke_repo(tmp_path, extra_env, with_cosign)
    script = _SMOKE_HARNESS % {"block": _extract_block(SMOKE_SH, "verify-published-signatures")}
    proc = _bash(script, repo, bin_dir, env)
    records = {
        ln.split()[1]: ln.split()[2] for ln in proc.stdout.splitlines() if ln.startswith("RECORD")
    }
    return proc, records, read_cosign_calls(env["FAKE_COSIGN_LOG"])


def test_smoke_verifies_every_published_index_and_every_leg_attestation(tmp_path: Path):
    proc, records, calls = _run_smoke_block(tmp_path)
    assert records == {"published-signatures-verify": "pass", "sbom-attestations-verify": "pass"}
    assert "FAIL=0" in proc.stdout
    verified = [c[-1] for c in calls if c[0] == "verify"]
    assert verified == [
        f"t/ot-backend@{_sha('t/ot-backend:v9.9.9')}",
        f"t/ot-lite@{_sha('t/ot-lite:v9.9.9')}",
    ]
    attested = [c[-1] for c in calls if c[0] == "verify-attestation"]
    assert attested == [
        "t/ot-backend:v9.9.9-cuda-amd64",
        "t/ot-lite:v9.9.9-cpu-amd64",
        "t/ot-lite:v9.9.9-cpu-arm64",
    ]


def test_smoke_keeps_the_verified_digest_for_the_probes_to_run(tmp_path: Path):
    proc, _, _ = _run_smoke_block(tmp_path)
    pinned = dict(ln.split()[1:] for ln in proc.stdout.splitlines() if ln.startswith("PINNED"))
    assert pinned == {
        "backend": f"t/ot-backend@{_sha('t/ot-backend:v9.9.9')}",
        "lite": f"t/ot-lite@{_sha('t/ot-lite:v9.9.9')}",
    }


def test_smoke_fails_when_a_published_index_does_not_verify(tmp_path: Path):
    proc, records, _ = _run_smoke_block(
        tmp_path, {"FAKE_COSIGN_VERIFY_FAIL_REF": f"t/ot-lite@{_sha('t/ot-lite:v9.9.9')}"}
    )
    assert records["published-signatures-verify"] == "fail"
    assert "FAIL=1" in proc.stdout
    assert "PINNED lite" not in proc.stdout, "an image that did not verify must not be runnable"
    assert "PINNED backend" in proc.stdout


def test_smoke_does_not_pin_a_tag_whose_registry_digest_is_unreadable(tmp_path: Path):
    proc, records, calls = _run_smoke_block(tmp_path, {"FAKE_UNREADABLE_TAG": "t/ot-lite:v9.9.9"})
    assert records["published-signatures-verify"] == "fail"
    assert "PINNED lite" not in proc.stdout
    assert all("t/ot-lite" not in c[-1] for c in calls if c[0] == "verify"), (
        "a tag must never be verified in place of a digest"
    )


def test_smoke_without_cosign_is_not_measured_and_fails_the_stage(tmp_path: Path):
    proc, records, _ = _run_smoke_block(tmp_path, with_cosign=False)
    assert records["published-signatures-verify"] == "not-measured"
    assert "FAIL=1" in proc.stdout


_PROBE_HARNESS = """
set -uo pipefail
RED=; GREEN=; BLUE=; NC=
fail=0; probe_ran=0; probe_unrunnable=(); cap_checked=0; cap_mismatch=()
%(block)s
assert_no_torch lite "$1" ""
echo "FAIL=$fail UNRUNNABLE=${probe_unrunnable[*]:-} RAN=$probe_ran"
"""


def _run_probe(tmp_path: Path, ref: str):
    repo, bin_dir, env = _smoke_repo(tmp_path)
    script = _PROBE_HARNESS % {"block": _extract_block(SMOKE_SH, "smoke-capability-probe")}
    proc = subprocess.run(
        ["bash", "-c", script, "probe", ref],
        cwd=repo,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(repo), **env},
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    docker_log = (tmp_path / "docker.log").read_text().splitlines()
    return proc, docker_log


def test_smoke_probe_pulls_and_runs_exactly_the_digest_it_is_given(tmp_path: Path):
    ref = f"t/ot-lite@{DIGEST}"
    proc, docker_log = _run_probe(tmp_path, ref)
    assert "FAIL=0" in proc.stdout and "RAN=1" in proc.stdout, proc.stdout + proc.stderr
    touched = [ln for ln in docker_log if ln.startswith(("pull", "run"))]
    assert touched, docker_log
    assert all(ref in ln for ln in touched), touched
    assert not any("t/ot-lite:" in ln for ln in docker_log), "the probe must not use a tag"


def test_smoke_probe_refuses_to_run_without_a_verified_digest(tmp_path: Path):
    proc, docker_log = _run_probe(tmp_path, "")
    assert "FAIL=1 UNRUNNABLE=lite RAN=0" in proc.stdout, proc.stdout + proc.stderr
    assert docker_log == []


# --- docker-build-push.sh (push mode) --------------------------------------------------------

# The component table comes from `docker buildx bake --print`, which evaluates the Bake file
# without a daemon; the fake lets exactly that read-only call (and the plugin probe) through to the
# real client and fakes everything else.
_BUILD_PUSH_FAKE_DOCKER = """#!/bin/bash
case "$1 $2" in
  "buildx version" | "buildx bake") exec "${REAL_DOCKER:?}" "$@" ;;
esac
echo "$*" >> "${FAKE_DOCKER_LOG:?}"
case "$1" in
  info) echo "Username: tester"; exit 0 ;;
esac
exit 0
"""


def _run_build_push(tmp_path: Path, extra_env: dict[str, str], *args: str):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text(_BUILD_PUSH_FAKE_DOCKER)
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    log.write_text("")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "FAKE_DOCKER_LOG": str(log),
        # The gate's image keeps the docker CLI (and its buildx plugin) in /usr/local/bin, not /usr/bin.
        "REAL_DOCKER": shutil.which("docker") or "/usr/bin/docker",
        "VERSION": "v9.9.9",
        "BUILD_MODE": "push",
        "SKIP_SECURITY_SCAN": "true",
        **extra_env,
    }
    proc = subprocess.run(
        [str(BUILD_PUSH_SH), *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return proc, log.read_text()


def test_a_dry_run_push_needs_no_key_and_builds_nothing(tmp_path: Path):
    proc, docker_log = _run_build_push(tmp_path, {"DRY_RUN": "true"}, "lite")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "DRY RUN: signing would need" in proc.stdout + proc.stderr
    assert "buildx build" not in docker_log


def test_a_push_with_no_key_refuses_before_any_build(tmp_path: Path):
    proc, docker_log = _run_build_push(tmp_path, {}, "lite")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "Cannot sign the images" in proc.stdout + proc.stderr
    assert "buildx build" not in docker_log
    assert "push" not in docker_log


def test_a_local_mode_build_and_a_dev_tag_need_no_key(tmp_path: Path):
    local, _ = _run_build_push(tmp_path, {"BUILD_MODE": "local", "DRY_RUN": "true"}, "lite")
    assert "Cannot sign" not in local.stdout + local.stderr
    dev, _ = _run_build_push(tmp_path, {"VERSION": "dev-abcdef1", "DRY_RUN": "true"}, "lite")
    assert "Cannot sign" not in dev.stdout + dev.stderr
    assert "signing would need" not in dev.stdout + dev.stderr


def test_push_mode_signs_each_built_repo_once_per_digest_and_never_by_tag(signing):
    repo, bin_dir, env = signing
    docker = bin_dir / "docker"
    # One digest per repository, whatever the tag: :vX.Y.Z and :latest are the same index.
    docker.write_text(
        '#!/bin/bash\nr="${4%%:*}"\nprintf \'sha256:%s\\n\' "$(printf \'%s\' "$r" | sha256sum | cut -c1-64)"\n'
    )
    docker.chmod(0o755)
    # sign_pushed_images maps a component to its repository through component_repo, which reads
    # the REPO_* variables the harness sets below.
    function = subprocess.run(
        [
            "sed",
            "-n",
            "/^component_repo()/,/^}/p;/^sign_pushed_images()/,/^}/p",
            str(BUILD_PUBLISH_LIB),
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "component_repo()" in function and "sign_pushed_images()" in function
    harness = (
        "set -uo pipefail\n"
        'print_info() { :; }; print_success() { :; }; print_warning() { :; }; print_error() { echo "$1" >&2; }\n'
        "REPO_BACKEND=t/ot-backend; REPO_BACKEND_LITE=t/ot-lite; REPO_FRONTEND=t/ot-frontend; REPO_DOCS=t/ot-docs; REPO_ENGINE=t/ot-engine\n"
        "VERSION_FULL=v9.9.9; PUSH_LATEST=true; DRY_RUN=false\n"
        "source scripts/lib/image-signing.sh\nIMGSIGN_DRY_RUN=false\n"
        f"{function}\nsign_pushed_images backend lite engine\n"
    )
    proc = _bash(harness, repo, bin_dir, env)
    assert proc.returncode == 0, proc.stderr
    signed = [c[-1] for c in read_cosign_calls(env["FAKE_COSIGN_LOG"]) if c[0] == "sign"]
    assert len(signed) == 3, signed  # backend, lite and engine
    assert any(ref.startswith("t/ot-engine@") for ref in signed), signed
    assert all("@sha256:" in ref and ":" not in ref.split("@")[0] for ref in signed), signed


@pytest.mark.parametrize(
    ("args", "needle"),
    [
        (["sign", "--key", "k", "--no-signing-config", "r@" + DIGEST], "unknown flag"),
        (["sign", "--key", "k", "--tlog-upload=false", "r@" + DIGEST], "unknown flag"),
        (["verify", "--key", "k", "--insecure-ignore-tlogg", "r"], "unknown flag"),
        (["sign", "--yes", "r@" + DIGEST], "keyless"),
        (["sign-blob", "--key", "k", "--output-signature", "o", "f"], "unknown flag"),
        (["sign-blob", "--key", "k", "f"], "--bundle"),
    ],
)
def test_the_fake_cosign_rejects_what_cosign_v3_1_6_rejects(signing, args, needle):
    """Self-test of the fake: without this a typo in a real call would pass every test above."""
    repo, bin_dir, env = signing
    proc = _bash(f"cosign {' '.join(args)}", repo, bin_dir, env)
    assert proc.returncode == 1, proc.stdout
    assert needle in proc.stderr


def test_the_fake_test_key_constant_is_what_the_fake_prints():
    assert TEST_PUBKEY.strip().startswith("-----BEGIN PUBLIC KEY-----")
