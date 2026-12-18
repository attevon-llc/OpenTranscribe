"""Where the rehearsal's secrets file comes from, and which scenario needs its token.

``scripts/release-tests/.env.test-secrets`` is git-ignored, so a git worktree has none while the
main checkout holds the operator's. Scenarios A and C used to copy the template into the checkout
and die ("created template ... fill in HUGGINGFACE_TOKEN"), which killed a whole rehearsal run from a
worktree on 2026-12-09 although the release under test needs no token (every engine set is ungated).
Only Scenario B does: its FROM releases load the gated PyAnnote community-1 pipeline with it.

The library is run from a copy inside a throwaway git repo and worktree, so no test ever resolves
(let alone sources) the operator's real secrets file. The values are fakes.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from tests.unit.support._shell_extract import extract_function

REPO = Path(__file__).resolve().parents[4]
TESTS_DIR = REPO / "scripts" / "release-tests"
LIB = TESTS_DIR / "lib" / "test-secrets.sh"
REL = "scripts/release-tests/.env.test-secrets"
FAKE = "hf_fake_for_tests_only"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def _checkouts(tmp_path: Path) -> tuple[Path, Path]:
    """A main checkout and a worktree of it, each with a copy of the library."""
    main = tmp_path / "main"
    (main / "scripts" / "release-tests" / "lib").mkdir(parents=True)
    shutil.copy2(LIB, main / "scripts" / "release-tests" / "lib" / "test-secrets.sh")
    (main / ".gitignore").write_text(".env.test-secrets\n", encoding="utf-8")
    _git(main, "init", "-q")
    _git(main, "add", "-A")
    _git(main, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "c1")
    wt = tmp_path / "wt"
    _git(main, "worktree", "add", "-q", str(wt))
    return main, wt


def _run(checkout: Path, body: str) -> subprocess.CompletedProcess[str]:
    script = (
        "set -uo pipefail\n"
        'gr_die() { echo "DIE: $*"; exit 1; }\n'
        'gr_warn() { echo "WARN: $*"; }\n'
        f'SCRIPT_DIR="{checkout}/scripts/release-tests"\n'
        f'LIB_DIR="$SCRIPT_DIR/lib"\n'
        '[[ -f "$LIB_DIR/test-secrets.sh" ]] && source "$LIB_DIR/test-secrets.sh"\n'
        f"{body}"
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        env={"PATH": "/usr/bin:/bin", "HOME": str(checkout)},
    )


def test_a_worktree_resolves_the_main_checkouts_file(tmp_path: Path) -> None:
    main, wt = _checkouts(tmp_path)
    (main / REL).write_text(f"HUGGINGFACE_TOKEN={FAKE}\n", encoding="utf-8")
    proc = _run(wt, "ts_secrets_file")
    assert proc.stdout.strip() == str(main / REL), proc.stderr


def test_an_empty_template_in_the_worktree_does_not_hide_the_filled_main_file(
    tmp_path: Path,
) -> None:
    main, wt = _checkouts(tmp_path)
    (main / REL).write_text(f'HUGGINGFACE_TOKEN="{FAKE}"\n', encoding="utf-8")
    (wt / REL).write_text("HUGGINGFACE_TOKEN=\nLLM_PROVIDER=\n", encoding="utf-8")
    proc = _run(wt, "ts_secrets_file")
    assert proc.stdout.strip() == str(main / REL), proc.stderr
    # With no filled file anywhere, the existing one is still used for its optional keys.
    (main / REL).unlink()
    proc = _run(wt, "ts_secrets_file")
    assert proc.stdout.strip() == str(wt / REL), proc.stderr


def test_the_checkouts_own_filled_file_wins(tmp_path: Path) -> None:
    main, wt = _checkouts(tmp_path)
    (main / REL).write_text("HUGGINGFACE_TOKEN=hf_main\n", encoding="utf-8")
    (wt / REL).write_text("HUGGINGFACE_TOKEN=hf_worktree\n", encoding="utf-8")
    proc = _run(wt, "ts_secrets_file")
    assert proc.stdout.strip() == str(wt / REL), proc.stderr


def test_only_a_non_empty_token_counts(tmp_path: Path) -> None:
    _, wt = _checkouts(tmp_path)
    cases = {
        "HUGGINGFACE_TOKEN=hf_x\n": "yes",
        'export HUGGINGFACE_TOKEN="hf_x"\n': "yes",
        "HUGGINGFACE_TOKEN=\n": "no",
        'HUGGINGFACE_TOKEN=""\n': "no",
        "HUGGINGFACE_TOKEN=  # fill me\n": "no",
        "# HUGGINGFACE_TOKEN=hf_x\n": "no",
    }
    for text, want in cases.items():
        (wt / REL).write_text(text, encoding="utf-8")
        proc = _run(wt, f'ts_secrets_has_hf_token "{wt / REL}" && echo yes || echo no')
        assert proc.stdout.strip() == want, text


def _scenario_fn(name: str) -> str:
    # All three scenarios share lib/scenario.sh; test-upgrade.sh sets the flag that makes the token required.
    fn = extract_function(TESTS_DIR / "lib" / "scenario.sh", "ensure_secrets_file")
    if name != "test-upgrade.sh":
        return fn
    assert "SCENARIO_REQUIRES_HF_TOKEN=1" in (TESTS_DIR / name).read_text(encoding="utf-8")
    return f"SCENARIO_REQUIRES_HF_TOKEN=1\n{fn}"


def test_fresh_install_and_lite_need_no_secrets_file_and_create_none(tmp_path: Path) -> None:
    _, wt = _checkouts(tmp_path)
    for name in ("test-fresh-install.sh", "test-lite-mode.sh"):
        proc = _run(wt, f"{_scenario_fn(name)}\nensure_secrets_file\necho rc=$?\n")
        assert "rc=0" in proc.stdout, (name, proc.stdout, proc.stderr)
        assert "DIE" not in proc.stdout, name
        assert not (wt / REL).exists(), f"{name} must never write a secrets file"


def test_fresh_install_reads_the_main_checkouts_optional_keys(tmp_path: Path) -> None:
    main, wt = _checkouts(tmp_path)
    (main / REL).write_text("LLM_PROVIDER=openai\n", encoding="utf-8")
    fn = _scenario_fn("test-fresh-install.sh")
    proc = _run(wt, f'{fn}\nensure_secrets_file\necho "provider=${{LLM_PROVIDER:-}}"\n')
    assert "provider=openai" in proc.stdout, proc.stdout + proc.stderr
    assert "WARN" not in proc.stdout


def test_upgrade_takes_the_token_from_the_main_checkout(tmp_path: Path) -> None:
    main, wt = _checkouts(tmp_path)
    (main / REL).write_text(f"HUGGINGFACE_TOKEN={FAKE}\n", encoding="utf-8")
    fn = _scenario_fn("test-upgrade.sh")
    proc = _run(wt, f"{fn}\nensure_secrets_file\nbash -c 'echo \"token=$HUGGINGFACE_TOKEN\"'\n")
    assert f"token={FAKE}" in proc.stdout, proc.stdout + proc.stderr


def test_upgrade_without_a_token_dies_naming_where_it_looked_and_why(tmp_path: Path) -> None:
    main, wt = _checkouts(tmp_path)
    (wt / REL).write_text("HUGGINGFACE_TOKEN=\n", encoding="utf-8")
    proc = _run(wt, f"{_scenario_fn('test-upgrade.sh')}\nensure_secrets_file\necho survived\n")
    assert "survived" not in proc.stdout
    assert str(wt / REL) in proc.stdout and str(main / REL) in proc.stdout
    assert "PyAnnote" in proc.stdout
