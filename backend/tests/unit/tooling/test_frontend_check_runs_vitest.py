"""The local frontend gate must run the frontend TESTS, not only the type-checker.

189 vitest files and ~1,750 tests ran in **no local gate at all**. The only invocations of
``npm run test`` / ``test:audit`` / ``test:audit:selftest`` in the whole repo were three steps
in ``.github/workflows/pre-commit.yml`` — CI only. ``scripts/dev/frontend-check.sh`` ran eslint,
``check:i18n``, ``svelte-check`` and (outside ``--check-only``) ``vite build``, and nothing in
``.pre-commit-config.yaml`` ran vitest either.

Both local callers pass ``--check-only``: ``scripts/test/run-dev-tests.sh``'s frontend phase, and
``scripts/test/test-matrix.sh``'s leg 1.4. So a green ``run-dev-tests.sh --full`` said nothing
whatsoever about 1,750 frontend tests, and the **pre-release rehearsal was equally blind** —
a defect could reach a release tag with every local gate green and only the PR's CI job able to
see it. Measured 2026-09-07 the moment it was wired in: 2 real failures in
``src/routes/login/page.test.ts``.

This module pins three properties, because losing any one restores the hole:

1. the three commands are invoked at all;
2. they are invoked **inside** ``--check-only`` (outside it, both local callers skip them and
   nothing changes);
3. a failure actually fails the script — asserted by RUNNING the real ``run_step`` against a
   failing command, not by reading it.

Point 3 has a specific history. The post-Claude-fix recheck used to carry a hand-written copy
of the check list, so a step added to the first pass and not to the copy would be silently
dropped as soon as an auto-fix succeeded: the recheck would pass on the two steps it knew about
and print "All frontend checks passed after Claude auto-fix" over a failing test suite. The
duplication is gone; test 4 below is what keeps it gone.
"""

from __future__ import annotations

import os
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "scripts" / "dev" / "frontend-check.sh"
# Sourcing a process substitution makes BASH_SOURCE `/dev/fd/N`, so the script's own relative
# `../lib/log.sh` would not resolve: point that one source line at the real library.
_STRIP_MAIN = (
    "sed -e 's/^main$//' "
    '-e \'s#"$(dirname "${BASH_SOURCE\\[0\\]}")/../lib/log.sh"#"'
    + str(REPO_ROOT / "scripts" / "lib" / "log.sh")
    + f"\"#' {SCRIPT!s}"
)


#: The npm scripts that carry the frontend's actual test evidence, and what each is for.
_REQUIRED_STEPS = {
    "test:coverage": "the vitest suite itself, with the coverage floors evaluated",
    "npm run test:audit:selftest": (
        "the auditor's own 27 cases. It runs FIRST because a detector that stops matching "
        "reports zero findings, which is indistinguishable from a clean suite"
    ),
    "npm run test:audit": "the frontend test-quality auditor (10 detectors)",
}


def _source() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _function_body(name: str) -> str:
    """The body of a shell function, up to its closing brace at column 0."""
    source = _source()
    marker = f"{name}() {{"
    assert marker in source, f"{name}() is not defined in frontend-check.sh"
    after = source.split(marker, 1)[1]
    body = after.split("\n}", 1)[0]
    assert body.strip(), f"{name}() parsed as empty — every check below would be vacuous"
    return body


def _uncommented(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


# --------------------------------------------------------------------------------------
# 1 + 2: the commands are invoked, and they are inside --check-only.
# --------------------------------------------------------------------------------------


def test_the_check_set_runs_vitest_and_both_auditors():
    body = _uncommented(_function_body("run_all_checks"))
    missing = [cmd for cmd in _REQUIRED_STEPS if cmd not in body]
    assert not missing, (
        f"scripts/dev/frontend-check.sh no longer invokes: {missing}. Purpose of each: "
        f"{ {k: v for k, v in _REQUIRED_STEPS.items() if k in missing} }. Without them this "
        "script proves the frontend COMPILES and nothing about whether it works, and — since "
        "run-dev-tests.sh and test-matrix.sh are its only local callers — nothing else locally "
        "runs the frontend suite either."
    )


def test_the_test_steps_are_not_gated_behind_the_build_flag():
    """`--check-only` must still run them, or both local callers skip them.

    ``run-dev-tests.sh --full`` and ``test-matrix.sh`` leg 1.4 both pass ``--check-only``.
    ``--check-only`` exists to skip the ``vite build`` (91.8 s of a 328 s whole-tree run,
    issue #688) — not to skip the tests, which measured 31.8 s for all three combined.
    """
    body = _uncommented(_function_body("run_all_checks"))
    build_guard = re.search(r'if\s+\[\s+"\$BUILD_ENABLED"\s*=\s*true\s+\]', body)
    assert build_guard, "the BUILD_ENABLED guard is gone — --check-only no longer skips anything"

    inside_build = body[build_guard.start() :]
    gated = [cmd for cmd in _REQUIRED_STEPS if cmd in inside_build]
    assert not gated, (
        f"these are inside the BUILD_ENABLED guard, so --check-only skips them: {gated}. Both "
        "local callers pass --check-only, so that is identical to not running them at all."
    )
    # ...and the guard is not vacuous: the build itself must still be behind it.
    assert "npm run build" in inside_build, (
        "npm run build is no longer inside the BUILD_ENABLED guard, so --check-only would run "
        "the 91.8 s vite build and the assertion above would pass for the wrong reason"
    )


# --------------------------------------------------------------------------------------
# 3: a failure actually fails the script. Executed, not read.
# --------------------------------------------------------------------------------------


def _drive_run_step(command: str) -> tuple[str, str]:
    """Source the REAL script (without running main) and drive `run_step` once."""
    harness = textwrap.dedent(
        f"""
        set -- --no-claude --check-only
        # Strip the trailing `main` invocation so sourcing defines functions without running
        # the gate. Everything else — set -euo pipefail, run_step, run_all_checks — is the
        # real code, which is the point: a re-implementation here would pass against a script
        # that no longer propagates failures.
        source <({_STRIP_MAIN})
        # Sourcing a process substitution makes BASH_SOURCE `/dev/fd/N`, so the script's own
        # SCRIPT_DIR/FRONTEND_DIR resolution lands on `/dev/frontend`. Re-point it: run_step's
        # `cd` would otherwise fail for every command and make the must-fire case below pass
        # for the wrong reason (it did, before this line).
        FRONTEND_DIR={REPO_ROOT!s}/frontend
        run_step "driven" "" {command}
        echo "CHECK_FAILED=$CHECK_FAILED"
        echo "CHECK_OUTPUT_LEN=${{#CHECK_OUTPUT}}"
        """
    )
    proc = subprocess.run(
        ["bash", "-c", harness], capture_output=True, text=True, timeout=60, cwd=str(REPO_ROOT)
    )
    return proc.stdout, proc.stderr


def test_a_failing_step_sets_the_failure_flag():
    """Must-fire: a non-zero step marks the run failed and captures its output."""
    out, err = _drive_run_step("bash -c 'echo boom >&2; exit 1'")
    assert "CHECK_FAILED=true" in out, f"a failing step did not fail the run.\n{out}\n{err}"
    assert "CHECK_OUTPUT_LEN=0" not in out, "a failing step recorded no output to report"


def test_a_passing_step_leaves_the_run_clean():
    """Must-stay-clean: without this, a `run_step` hardcoded to fail would pass the test above."""
    out, err = _drive_run_step("true")
    assert "CHECK_FAILED=false" in out, f"a passing step marked the run failed.\n{out}\n{err}"
    assert "CHECK_OUTPUT_LEN=0" in out, "a passing step recorded failure output"


# --------------------------------------------------------------------------------------
# 4: one check list, not two.
# --------------------------------------------------------------------------------------


def test_the_recheck_reuses_the_same_check_set():
    """The recheck after a Claude auto-fix must not re-list a subset of the steps.

    A subset there means: auto-fix succeeds, recheck passes on the steps it knows about, and
    the script returns 0 with "All frontend checks passed after Claude auto-fix" while a test
    suite it never re-ran is red.
    """
    main_body = _uncommented(_function_body("main"))
    assert main_body.count("run_all_checks") >= 2, (
        "main() calls run_all_checks fewer than twice — the first pass and the "
        "recheck-after-Claude-fix must both go through the same list"
    )
    strays = [cmd for cmd in _REQUIRED_STEPS if cmd in main_body]
    strays += [c for c in ("npm run build", "npx svelte-check") if c in main_body]
    assert not strays, (
        f"main() invokes checks directly instead of via run_all_checks: {strays}. A second "
        "hand-written list is how a step gets added to one path and forgotten in the other."
    )


# --------------------------------------------------------------------------------------
# 5: an unwritable build output is reported before `vite build` empties dist (#1372).
# --------------------------------------------------------------------------------------


def _run_writable_check(workdir: Path) -> subprocess.CompletedProcess[str]:
    harness = textwrap.dedent(
        f"""
        set -- --no-claude --check-only
        source <({_STRIP_MAIN})
        cd {workdir!s}
        check_build_output_writable dist
        """
    )
    return subprocess.run(["bash", "-c", harness], capture_output=True, text=True, timeout=60)


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root can write anywhere; the check needs a non-root user"
)
def test_unwritable_dist_subdirectory_fails_with_an_ownership_message(tmp_path: Path):
    """Must-fire: a read-only directory under dist is named, with the chown fix."""
    locked = tmp_path / "dist" / "assets"
    locked.mkdir(parents=True)
    (locked / "x.js").write_text("x")
    locked.chmod(0o555)
    try:
        proc = _run_writable_check(tmp_path)
    finally:
        locked.chmod(0o755)
    assert proc.returncode != 0, proc.stdout
    assert "not writable" in proc.stdout and "chown" in proc.stdout, proc.stdout
    assert "dist/assets" in proc.stdout, proc.stdout


def test_writable_or_absent_dist_passes(tmp_path: Path):
    """Must-stay-clean: no dist at all, and a normal writable dist, both pass."""
    assert _run_writable_check(tmp_path).returncode == 0
    (tmp_path / "dist" / "assets").mkdir(parents=True)
    assert _run_writable_check(tmp_path).returncode == 0


def test_build_is_skipped_when_the_output_is_unwritable():
    """The vite build must sit in the else-branch of the writability check, never before it."""
    body = _uncommented(_function_body("run_all_checks"))
    check_at = body.index("check_build_output_writable")
    assert check_at < body.index("npm run build"), "writability check must precede the build"


# --------------------------------------------------------------------------------------
# 5: --related-only narrows ONLY the commit-stage hook; every full-suite caller keeps it.
# --------------------------------------------------------------------------------------


def _hook_entries() -> dict[str, str]:
    config = (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    pairs = re.findall(
        r"- id: (frontend-check|frontend-build)\n\s+name: .*\n\s+entry: (.*)\n", config
    )
    entries = dict(pairs)
    assert set(entries) == {"frontend-check", "frontend-build"}, (
        f"hook entries not found: {entries}"
    )
    return entries


def test_only_the_commit_stage_hook_runs_the_related_subset():
    """The commit hook runs `vitest related` on staged files; the full suite runs elsewhere.

    A one-line CSS commit ran all ~1,750 tests with coverage, and with several lanes queued on
    the shared commit lock each commit waited 20-30 minutes (owner decision 2026-11-11). The
    full suite and its coverage floors must still run at push stage, in CI (which runs both
    stages) and in the two local callers; a ``--related-only`` anywhere else would hide them.
    """
    entries = _hook_entries()
    assert "--related-only" in entries["frontend-check"], entries["frontend-check"]
    assert "--related-only" not in entries["frontend-build"], (
        "the push-stage hook is where the full vitest suite and coverage floors run"
    )
    for caller in ("scripts/test/run-dev-tests.sh", "scripts/test/test-matrix.sh"):
        text = (REPO_ROOT / caller).read_text(encoding="utf-8")
        assert "--related-only" not in text, f"{caller} must run the full frontend suite"


def test_the_related_branch_still_falls_back_to_the_full_coverage_run():
    body = _uncommented(_function_body("run_all_checks"))
    assert "vitest related --run" in body, "the commit-stage branch no longer runs vitest related"
    # The `else` that closes the RELATED_ONLY `if` sits at the same indent as that `if`; a
    # bare partition("else") lands on the inner no-staged-files branch instead.
    guard = re.search(
        r'^( *)if \[ "\$\{RELATED_ONLY:-false\}" = true \]; then$', body, re.MULTILINE
    )
    assert guard, "the RELATED_ONLY branch is gone from run_all_checks"
    indent = guard.group(1)
    branch = body[guard.end() :]
    closing = re.search(rf"^{indent}else$", branch, re.MULTILINE)
    assert closing, "the RELATED_ONLY branch has no else (the full-suite fallback)"
    related, full = branch[: closing.start()], branch[closing.end() :]
    assert "vitest related --run" in related
    assert "test:coverage" not in related
    assert "npm run --ignore-scripts test:coverage" in full.split(f"\n{indent}fi", 1)[0], (
        "without --related-only the script must still run the full suite with coverage floors"
    )


# --------------------------------------------------------------------------------------
# 6: eslint and the i18n check run beside svelte-check, and their failures still count.
# --------------------------------------------------------------------------------------

# ``npm run lint`` and ``npm run check:i18n`` succeed only if svelte-check has started while
# they are still running; run one after the other, they give up (bounded) and fail.
_FAKE_NPM = """#!/bin/bash
case "$*" in
    "run lint" | "run check:i18n")
        for _ in $(seq 100); do
            [ -e "$MARKS/svelte-check-started" ] && break
            sleep 0.05
        done
        [ -e "$MARKS/svelte-check-started" ] || { echo "svelte-check had not started"; exit 1; }
        [ "$2" != "${FAKE_FAIL:-}" ] || { echo "planted $2 error"; exit 1; }
        ;;
esac
exit 0
"""
_FAKE_NPX = """#!/bin/bash
[ "$1" != svelte-check ] || touch "$MARKS/svelte-check-started"
exit 0
"""


def _run_checks_with_fake_tools(tmp_path: Path, failing: str) -> str:
    frontend = tmp_path / "frontend"
    bin_dir = tmp_path / "bin"
    for folder in (frontend, bin_dir):
        folder.mkdir(parents=True)
    (frontend / "package-lock.json").write_text("{}")
    for name, body in (("npm", _FAKE_NPM), ("npx", _FAKE_NPX)):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    harness = textwrap.dedent(
        f"""
        set -- --no-claude --check-only
        source <({_STRIP_MAIN})
        FRONTEND_DIR={frontend!s}
        run_all_checks
        echo "CHECK_FAILED=$CHECK_FAILED"
        echo "$CHECK_OUTPUT"
        """
    )
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "MARKS": str(tmp_path),
        "FAKE_FAIL": failing,
    }
    proc = subprocess.run(
        ["bash", "-c", harness], capture_output=True, text=True, timeout=120, env=env
    )
    return proc.stdout + proc.stderr


def test_eslint_and_i18n_run_while_svelte_check_runs(tmp_path: Path):
    out = _run_checks_with_fake_tools(tmp_path, failing="")
    assert "CHECK_FAILED=false" in out, out


@pytest.mark.parametrize("failing", ["lint", "check:i18n"])
def test_a_failure_of_a_parallel_step_still_fails_the_run(tmp_path: Path, failing: str):
    out = _run_checks_with_fake_tools(tmp_path, failing=failing)
    assert "CHECK_FAILED=true" in out, out
    assert f"planted {failing} error" in out, out
