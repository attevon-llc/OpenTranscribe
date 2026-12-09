"""``RELEASE_REHEARSE_SOURCE=local``: rehearse the exact local commit without pushing it.

The installer and ``update-full`` download every release-manifest.txt file from
``<raw base>/<branch>/``; the base was always raw.githubusercontent.com, so a rehearsal needed the
branch pushed (against the owner's no-push-until-it-works rule). Both scripts now read
``OPENTRANSCRIBE_RAW_BASE`` (unset for every real install), and
``scripts/release/rehearse-local-source.sh`` serves ``git archive HEAD`` of the manifest files on a
loopback port and proves each served file equals ``git show HEAD:<path>``.

The library is driven for real here: a throwaway git repo, a real ``python3 -m http.server`` on
127.0.0.1, real curl. No network beyond loopback.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.unit._shell_extract import INSTALLER
from tests.unit._shell_extract import MANAGER
from tests.unit._shell_extract import extract_function

REPO = Path(__file__).resolve().parents[3]
LIB = REPO / "scripts" / "release" / "rehearse-local-source.sh"
REHEARSE = REPO / "scripts" / "release" / "65-rehearse.sh"
GITHUB = "https://raw.githubusercontent.com/attevon-llc/OpenTranscribe"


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
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "c1")
    return repo


def _bash(repo: Path, body: str) -> subprocess.CompletedProcess[str]:
    script = f'set -uo pipefail\nREPO_ROOT="{repo}"\nsource "{LIB}"\n{body}'
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)


def test_serves_exactly_head_and_stops(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    proc = _bash(
        repo,
        "rls_start v1 feature/x || exit 9\n"
        'echo "BASE=$OPENTRANSCRIBE_RAW_BASE ASSETS=$OPENTRANSCRIBE_RELEASE_ASSET_BASE"\n'
        'curl -fsS "$OPENTRANSCRIBE_RAW_BASE/feature%2Fx/conf/b.yml"\n'
        'curl -fsS -o /dev/null -w "%{http_code}\\n" "$OPENTRANSCRIBE_RAW_BASE/feature/x/not-shipped.txt"\n'
        'base="$OPENTRANSCRIBE_RAW_BASE"; rls_stop\n'
        'curl -fsS --max-time 2 "$base/feature/x/a.txt" >/dev/null 2>&1 && echo STILL-UP || echo STOPPED\n',
    )
    assert proc.returncode == 0, proc.stderr
    assert "BASE=http://127.0.0.1:" in proc.stdout
    assert "ASSETS=http://127.0.0.1:" in proc.stdout
    assert "beta: 1" in proc.stdout, "the URL-encoded branch path the installer uses must resolve"
    assert "404" in proc.stdout, "only the manifest's files are served"
    assert "STOPPED" in proc.stdout
    assert "each equal to HEAD" in proc.stderr


def test_a_served_file_that_differs_from_head_fails_verification(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    proc = _bash(
        repo,
        "rls_start v1 main || exit 9\n"
        'echo tampered > "$RLS_ROOT/main/a.txt"\n'
        "rls_verify main; rc=$?; rls_stop; exit $rc\n",
    )
    assert proc.returncode == 1
    assert "served a.txt differs from HEAD" in proc.stderr


def test_an_uncommitted_change_refuses_to_serve(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo / "a.txt").write_text("edited\n", encoding="utf-8")
    proc = _bash(repo, "rls_start v1 main; echo rc=$?; echo pid=${RLS_PID:-none}")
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
    text = REHEARSE.read_text(encoding="utf-8")
    assert 'REHEARSE_SOURCE="${RELEASE_REHEARSE_SOURCE:-origin}"' in text, (
        "origin stays the default"
    )
    local_at = text.index('if [[ "$REHEARSE_SOURCE" == "local" ]]')
    assert local_at < text.index('rehearse_remote_matches_local "$TO_BRANCH"')
    restore = text[text.index("restore_live_stack() {") :]
    assert "rls_stop" in restore.split("\n}\n", 1)[0], "the EXIT trap stops the file server"
