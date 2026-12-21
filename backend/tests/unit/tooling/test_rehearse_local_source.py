"""``RELEASE_REHEARSE_SOURCE=local``: rehearse the exact local commit without pushing it.

The installer downloads every release-manifest.txt file from ``<raw base>/<ref>/`` and, before it
keeps any, fetches the signed file list from ``<asset base>`` over https ONLY. Both bases default to
GitHub (``OPENTRANSCRIBE_RAW_BASE`` / ``OPENTRANSCRIBE_RELEASE_ASSET_BASE``, unset for every real
install). ``scripts/release/rehearse-local-source.sh`` serves ``git archive HEAD`` of the manifest
files over loopback TLS as the VERSION under test, with a release-artifacts.sums built for HEAD and
signed by a throwaway key, and hands the scenarios HEAD's installer with only its keyring swapped.

The first version served plain http and pointed the installer at the branch: the https-only fetch of
the signed list returned HTTP 000 and the installer refused every local rehearsal (2026-12-09).

The library is driven for real here: a throwaway git repo carrying the real installer and signing
library, a real TLS ``http.server`` on 127.0.0.1, real curl and openssl. No network beyond loopback.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.support._shell_extract import INSTALLER
from tests.unit.support._shell_extract import MANAGER
from tests.unit.support._shell_extract import extract_function

REPO = Path(__file__).resolve().parents[4]
LIB = REPO / "scripts" / "release" / "rehearse-local-source.sh"
REHEARSE = REPO / "scripts" / "release" / "65-rehearse.sh"
INSTALL_SOURCE = REPO / "scripts" / "release-tests" / "lib" / "install-source.sh"
GITHUB = "https://raw.githubusercontent.com/attevon-llc/OpenTranscribe"
# What signing_build_sums and the installer copy need from the real tree.
TOOLING = (
    "setup-opentranscribe.sh",
    "opentranscribe.sh",
    "scripts/release/signing-lib.sh",
    "scripts/lib/release-verify.sh",
    "scripts/lib/image-signing.sh",
)
BEGIN = "# --- BEGIN release-verify"
END = "# --- END release-verify ---"
KEYRING_OPEN = "cat <<'OT_RELEASE_KEYRING'"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "conf").mkdir(parents=True)
    (repo / "release-manifest.txt").write_text(
        "# the deployment files\na.txt\nconf/b.yml\tpreserve\n", encoding="utf-8"
    )
    (repo / "a.txt").write_text("alpha\n", encoding="utf-8")
    (repo / "conf" / "b.yml").write_text("beta: 1\n", encoding="utf-8")
    (repo / "not-shipped.txt").write_text("x\n", encoding="utf-8")
    for rel in TOOLING:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, repo / rel)
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "c1")
    return repo


def _env() -> dict[str, str]:
    drop = {
        "OPENTRANSCRIBE_RAW_BASE",
        "OPENTRANSCRIBE_RELEASE_ASSET_BASE",
        "OPENTRANSCRIBE_API_BASE",
        "CURL_CA_BUNDLE",
        "OT_REHEARSE_INSTALLER",
        "OT_REHEARSE_MANAGER",
        "OT_REHEARSE_INSTALL_VERSION",
        "OPENTRANSCRIBE_ALLOW_UNSIGNED",
        "RELEASE_ALLOW_UNSIGNED",
    }
    return {k: v for k, v in os.environ.items() if k not in drop}


def _bash(repo: Path, body: str) -> subprocess.CompletedProcess[str]:
    script = f'set -uo pipefail\nREPO_ROOT="{repo}"\nsource "{LIB}"\n{body}'
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=120, env=_env()
    )


def _verify_lib_of(installer: str) -> str:
    """Shell that sources the release-verify block of ``installer`` (a shell expression)."""
    return (
        f"awk -v b='{BEGIN}' -v e='{END}' "
        "'$0 == e { on = 0 } on { print } index($0, b) == 1 { on = 1 }' "
        f'"{installer}" > "$RLS_ROOT/lib-under-test.sh"\n'
        'source "$RLS_ROOT/lib-under-test.sh"\n'
    )


def test_serves_exactly_head_over_tls_as_the_version_and_stops(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    proc = _bash(
        repo,
        "rls_start 1.2.3 || exit 9\n"
        'echo "BASE=$OPENTRANSCRIBE_RAW_BASE ASSETS=$OPENTRANSCRIBE_RELEASE_ASSET_BASE"\n'
        'echo "VERSION=$OT_REHEARSE_INSTALL_VERSION"\n'
        'echo "API=$OPENTRANSCRIBE_API_BASE"\n'
        'curl -fsS "$OPENTRANSCRIBE_API_BASE/releases/latest"\n'
        'curl -fsS "$OPENTRANSCRIBE_RAW_BASE/v1.2.3/conf/b.yml"\n'
        'curl -sS -o /dev/null -w "%{http_code}\\n" "$OPENTRANSCRIBE_RAW_BASE/v1.2.3/not-shipped.txt"\n'
        'base="$OPENTRANSCRIBE_RAW_BASE"; rls_stop\n'
        'curl -fsS --max-time 2 "$base/v1.2.3/a.txt" >/dev/null 2>&1 && echo STILL-UP || echo STOPPED\n',
    )
    assert proc.returncode == 0, proc.stderr
    base = proc.stdout.split("BASE=", 1)[1].split()[0]
    assert base.startswith("https://127.0.0.1:"), (
        "the installer fetches the signed list over https only"
    )
    assert f"ASSETS={base}/releases/v1.2.3" in proc.stdout
    assert "VERSION=v1.2.3" in proc.stdout, "the installer pins a bare number with its v"
    assert f"API={base}" in proc.stdout
    assert '{"tag_name": "v1.2.3"}' in proc.stdout, (
        "an unpinned install's update-full resolves the served version as the latest release"
    )
    assert "beta: 1" in proc.stdout, "CURL_CA_BUNDLE makes plain curl trust the loopback server"
    assert "404" in proc.stdout, "only the manifest's files are served"
    assert "STOPPED" in proc.stdout
    assert "accepted by the installer's signature check" in proc.stderr


def test_the_installer_copy_verifies_the_served_release_with_no_override(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    proc = _bash(
        repo,
        "rls_start v1.2.3 || exit 9\n"
        + _verify_lib_of("$OT_REHEARSE_INSTALLER")
        + 'release_signing_begin "$OT_REHEARSE_INSTALL_VERSION"; echo "begin=$? mode=$RELEASE_SIGNING_MODE"\n'
        'curl -fsS "$OPENTRANSCRIBE_RAW_BASE/v1.2.3/a.txt" -o "$RLS_ROOT/a.new"\n'
        'release_signing_check_staged "$RLS_ROOT/a.new" a.txt; echo "staged=$?"\n'
        'echo evil > "$RLS_ROOT/a.new"\n'
        'release_signing_check_staged "$RLS_ROOT/a.new" a.txt; echo "tampered=$?"\n'
        "rls_stop\n",
    )
    assert "begin=0 mode=verified" in proc.stdout, proc.stdout + proc.stderr
    assert "staged=0" in proc.stdout
    assert "tampered=1" in proc.stdout, "the per-file hash check is live, not bypassed"


def test_the_published_keyring_refuses_the_rehearsal_signature(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    proc = _bash(
        repo,
        "rls_start v1.2.3 || exit 9\n"
        + _verify_lib_of(str(repo / "setup-opentranscribe.sh"))
        + 'release_signing_begin v1.2.3; echo "begin=$?"\nrls_stop\n',
    )
    assert "begin=1" in proc.stdout, proc.stdout + proc.stderr
    assert "INVALID" in proc.stderr, "the throwaway key is trusted only by the rehearsal copy"


@pytest.mark.parametrize(
    ("variable", "original"),
    [("OT_REHEARSE_INSTALLER", INSTALLER), ("OT_REHEARSE_MANAGER", MANAGER)],
)
def test_the_rehearsal_copies_differ_from_head_only_in_their_keyring(
    tmp_path: Path, variable: str, original: Path
) -> None:
    repo = _repo(tmp_path)
    proc = _bash(repo, f'rls_start v1.2.3 || exit 9\necho "COPY=${variable}"\nrls_stop\n')
    assert proc.returncode == 0, proc.stderr
    copy = Path(proc.stdout.split("COPY=", 1)[1].split()[0]).read_text(encoding="utf-8")
    head = original.read_text(encoding="utf-8")

    def outside_keyring(text: str) -> tuple[list[str], list[str]]:
        lines = text.splitlines()
        at = next(i for i, ln in enumerate(lines) if ln.rstrip().endswith(KEYRING_OPEN))
        close = lines.index("OT_RELEASE_KEYRING", at)
        return lines[: at + 1] + lines[close:], lines[at + 1 : close]

    copy_rest, copy_ring = outside_keyring(copy)
    head_rest, head_ring = outside_keyring(head)
    assert copy_rest == head_rest
    assert copy_ring != head_ring
    assert sum("BEGIN PUBLIC KEY" in ln for ln in copy_ring) == 1, "exactly the throwaway key"


def test_the_manager_copy_verifies_the_served_release_by_its_pin_and_keyring(
    tmp_path: Path,
) -> None:
    """Scenario B-doc runs this copy: HEAD's pin accepts HEAD's verifier, its keyring the rehearsal key."""
    repo = _repo(tmp_path)
    sections = (
        "/^ot_release_keyring()/,/^}/p; /^OT_RELEASE_VERIFY_SHA256=/p; "
        "/^ot_verifier_digest()/,/^}/p; /^update_load_verifier()/,/^}/p"
    )
    proc = _bash(
        repo,
        "rls_start v1.2.3 || exit 9\n"
        "RED=''; YELLOW=''; GREEN=''; BLUE=''; NC=''\n"
        f'eval "$(sed -n \'{sections}\' "$OT_REHEARSE_MANAGER")"\n'
        f'cd "{repo}"\n'
        'update_load_verifier v1.2.3 "$OPENTRANSCRIBE_RAW_BASE/v1.2.3"; echo "load=$?"\n'
        'release_signing_begin v1.2.3; echo "begin=$? mode=$RELEASE_SIGNING_MODE"\n'
        "rls_stop\n",
    )
    assert "load=0" in proc.stdout, proc.stdout + proc.stderr
    assert "begin=0 mode=verified" in proc.stdout, proc.stdout + proc.stderr


def test_a_served_file_that_differs_from_head_fails_verification(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    proc = _bash(
        repo,
        "rls_start v1 || exit 9\n"
        'echo tampered > "$RLS_ROOT/www/v1/a.txt"\n'
        "rls_verify v1; rc=$?; rls_stop; exit $rc\n",
    )
    assert proc.returncode == 1
    assert "served a.txt differs from HEAD" in proc.stderr


def test_a_tampered_signed_list_fails_verification(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    proc = _bash(
        repo,
        "rls_start v1 || exit 9\n"
        'echo "# extra" >> "$RLS_ROOT/www/releases/v1/release-artifacts.sums"\n'
        "rls_verify v1; rc=$?; rls_stop; exit $rc\n",
    )
    assert proc.returncode == 1
    assert "signature check refused the served release v1" in proc.stderr


def test_the_signing_key_does_not_outlive_the_signature(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    proc = _bash(repo, 'rls_start v1 || exit 9\nls "$RLS_ROOT"; rls_stop\n')
    assert proc.returncode == 0, proc.stderr
    assert "sign.key" not in proc.stdout.split()


def test_an_uncommitted_change_refuses_to_serve(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("edited\n", encoding="utf-8")
    proc = _bash(repo, "rls_start v1; echo rc=$?; echo pid=${RLS_PID:-none}")
    assert "rc=1" in proc.stdout and "pid=none" in proc.stdout
    assert "uncommitted" in proc.stderr


def test_both_install_scripts_read_the_base_and_default_to_github() -> None:
    for script in (INSTALLER, MANAGER):
        text = script.read_text(encoding="utf-8")
        live = [ln for ln in text.splitlines() if "raw.githubusercontent.com/attevon-llc" in ln]
        assert live, script.name
        for line in live:
            if line.lstrip().startswith("#"):
                continue
            assert f"${{OPENTRANSCRIBE_RAW_BASE:-{GITHUB}}}" in line, (
                f"{script.name}: {line.strip()}"
            )


def test_the_manager_builds_its_urls_from_the_base() -> None:
    fn = extract_function(MANAGER, "raw_url_for")
    body = f'deployment_ref() {{ printf "v1.2.3\\tpinned"; }}\n{fn}\nraw_url_for docker-compose.yml'
    env = {k: v for k, v in os.environ.items() if k != "OPENTRANSCRIBE_RAW_BASE"}
    default = subprocess.run(
        ["bash", "-c", body], capture_output=True, text=True, env=env, check=True
    )
    assert default.stdout.strip() == f"{GITHUB}/v1.2.3/docker-compose.yml"
    local = subprocess.run(
        ["bash", "-c", body],
        capture_output=True,
        text=True,
        env={**env, "OPENTRANSCRIBE_RAW_BASE": "http://127.0.0.1:9"},
        check=True,
    )
    assert local.stdout.strip() == "http://127.0.0.1:9/v1.2.3/docker-compose.yml"


def test_rehearse_local_mode_skips_origin_and_always_stops_the_server() -> None:
    # rehearse_prepare_source (rehearse-scenarios.sh) and the EXIT trap (65-rehearse.sh).
    scenarios = REHEARSE.with_name("rehearse-scenarios.sh")
    text = scenarios.read_text(encoding="utf-8") + "\n" + REHEARSE.read_text(encoding="utf-8")
    assert 'REHEARSE_SOURCE="${RELEASE_REHEARSE_SOURCE:-origin}"' in text, (
        "origin stays the default"
    )
    local_at = text.index('if [[ "$REHEARSE_SOURCE" == "local" ]]')
    assert local_at < text.index('rehearse_remote_matches_local "$TO_BRANCH"')
    assert 'rls_start "$VERSION"' in text
    restore = text[text.index("restore_live_stack() {") :]
    assert "rls_stop" in restore.split("\n}\n", 1)[0], "the EXIT trap stops the file server"


def _rehearse_branch_block() -> str:
    # rehearse_prepare_source lives in the stage's scenario units (rehearse-scenarios.sh).
    text = REHEARSE.with_name("rehearse-scenarios.sh").read_text(encoding="utf-8")
    start = text.index('REHEARSE_SOURCE="${RELEASE_REHEARSE_SOURCE:-origin}"')
    # The body of rehearse_prepare_source: the branch-under-test preparation every mode runs.
    return text[start : text.index("\n}\n", start)]


def test_local_mode_never_exports_the_unsigned_override() -> None:
    block = _rehearse_branch_block()
    local_arm = block[block.rindex('if [[ "$REHEARSE_SOURCE" == "local" ]]') :].split("else", 1)[0]
    assert "ALLOW_UNSIGNED" not in local_arm
    assert block.count('export OPENTRANSCRIBE_ALLOW_UNSIGNED="$TO_BRANCH"') == 1


def _install_source(env_extra: dict[str, str], body: str) -> subprocess.CompletedProcess[str]:
    script = f'set -euo pipefail\nREPO_ROOT=/repo\nsource "{INSTALL_SOURCE}"\n{body}'
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={**_env(), **env_extra},
        timeout=30,
    )


def test_the_one_liner_installs_the_version_with_the_rehearsal_installer(tmp_path: Path) -> None:
    copy = tmp_path / "setup-opentranscribe.sh"
    copy.write_text("#!/bin/bash\n", encoding="utf-8")
    body = 'e=(); is_one_liner_ref_env e; printf "%s\\n" "${e[@]}"; is_one_liner_script\n'
    local = _install_source(
        {
            "TO_BRANCH": "feat/x",
            "OT_REHEARSE_INSTALL_VERSION": "v1.2.3",
            "OT_REHEARSE_INSTALLER": str(copy),
        },
        body,
    )
    assert local.stdout.split() == ["OPENTRANSCRIBE_VERSION=v1.2.3", str(copy)], local.stderr
    origin = _install_source({"TO_BRANCH": "feat/x"}, body)
    assert origin.stdout.split() == [
        "OPENTRANSCRIBE_BRANCH=feat/x",
        "/repo/setup-opentranscribe.sh",
    ], origin.stderr
    half = _install_source({"TO_BRANCH": "feat/x", "OT_REHEARSE_INSTALL_VERSION": "v1"}, body)
    assert half.returncode != 0, "a version without the rehearsal installer must not run"


def test_both_scenarios_run_the_one_liner_through_install_source() -> None:
    for name in ("test-fresh-install.sh", "test-lite-mode.sh"):
        text = (REPO / "scripts" / "release-tests" / name).read_text(encoding="utf-8")
        assert 'source "$LIB_DIR/install-source.sh"' in text, name
        assert 'env "${ref_env[@]}"' in text and 'bash "$installer"' in text, name
        assert 'bash "$REPO_ROOT/setup-opentranscribe.sh"' not in text, name


def test_two_legs_serving_at_once_keep_their_own_files(tmp_path: Path) -> None:
    """Pre-review 2026-12-21 F3: the round starts rh-B-stock and rh-B-v0.6.0 at the same instant,
    and every rls_start used one root that it deleted first. The second leg then replaced the
    first leg's CA bundle, key and served tree under it (TLS failure, or a signature check
    against the other tree). Each pipeline leg (OT_PIPELINE_LEG) gets its own root."""
    repo = _repo(tmp_path)
    proc = _bash(
        repo,
        "export OT_PIPELINE_LEG=rh-B-stock\nrls_start 1.2.3 || exit 9\n"
        'a_root="$RLS_ROOT" a_ca="$CURL_CA_BUNDLE" a_base="$OPENTRANSCRIBE_RAW_BASE" a_pid="$RLS_PID"\n'
        'RLS_PID=""\nexport OT_PIPELINE_LEG=rh-B-v0.6.0\nrls_start 1.2.3 || exit 8\n'
        'echo "A_ROOT=$a_root B_ROOT=$RLS_ROOT"\n'
        'CURL_CA_BUNDLE="$a_ca" curl -fsS --max-time 5 "$a_base/v1.2.3/a.txt" && echo A-STILL-SERVES\n'
        'rls_stop; RLS_PID="$a_pid"; rls_stop\n',
    )
    assert proc.returncode == 0, proc.stderr
    a_root = proc.stdout.split("A_ROOT=", 1)[1].split()[0]
    b_root = proc.stdout.split("B_ROOT=", 1)[1].split()[0]
    assert a_root != b_root
    assert a_root.endswith("rehearse-src-rh-B-stock"), a_root
    assert "A-STILL-SERVES" in proc.stdout, (
        f"the second leg's rls_start broke the first leg's server:\n{proc.stderr}"
    )


def test_outside_the_pipeline_the_root_is_the_documented_one(tmp_path: Path) -> None:
    """CONTROL: a manual `release.sh rehearse` (no OT_PIPELINE_LEG) keeps .release/<v>/rehearse-src."""
    repo = _repo(tmp_path)
    proc = _bash(
        repo, 'unset OT_PIPELINE_LEG\nrls_start v1 || exit 9\necho "ROOT=$RLS_ROOT"; rls_stop\n'
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.split("ROOT=", 1)[1].split()[0] == str(
        repo / ".release" / "v1" / "rehearse-src"
    )
