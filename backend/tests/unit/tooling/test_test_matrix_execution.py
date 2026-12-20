"""`scripts/test/test-matrix.sh` must RUN its legs, not print a placeholder that reads like coverage.

Stages 2, 3 and 4 used to check a precondition (is the stack up / down / are the scanners
installed) and then write ``NOT-MEASURED … execution is a separate, future effort`` to the report
and return 0. So ``test-matrix.sh all`` exited 0 having proven the eight fast static checks and
the leg table's own doc-sync — and nothing at all about GPU scaling, diarization providers, lite
mode, auth, PKI, fresh install or upgrade, despite listing every one of them.

That is worse than having no leg: a green checklist is read as evidence. These tests are the
guard against it coming back, plus the invariants that keep the leg table honest — every command
must name a file that exists, and every leg must declare which of this repo's TWO exit-code
conventions its command follows.
"""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
MATRIX = REPO_ROOT / "scripts" / "test" / "test-matrix.sh"
DOC = REPO_ROOT / "docs-site" / "docs" / "developer-guide" / "full-test-matrix.md"
DOC_PROD = DOC.with_name("test-matrix-prod.md")

# The three scripts that use the smoke convention (`0 pass · 1 fail · 4 NOT MEASURED`) rather
# than the standard one this repo shares between release.sh and test-matrix.sh
# (`0 pass · 1 gate · 2 misuse · 3 precondition · 4 operator abort`). Exit 4 means different
# things in the two, which is exactly why each leg has to declare which one it follows.
SMOKE_CONTRACT_SCRIPTS = {
    "scripts/test/gpu-scale-smoke.sh",
    "scripts/engine/engine-smoke.sh",
    "scripts/test/lite-smoke.sh",
}

KNOWN_CONTRACTS = {"standard", "smoke"}


def _matrix_source() -> str:
    return MATRIX.read_text(encoding="utf-8")


def _legs() -> list[tuple[str, str, str, str, str]]:
    """(id, stage, description, command, exit-contract) for every LEGS entry.

    Deliberately TOLERANT of a short entry (missing contract -> ""), and asserts nothing: it is
    called at module scope by @parametrize, so a hard assert here turns every test in the file
    into one collection error and hides which invariant actually broke. The shape is asserted by
    test_every_leg_entry_has_all_five_fields below, where a failure names the offending row.
    """
    source = _matrix_source()
    block = re.search(r"^LEGS=\(\n(.*?)^\)", source, re.DOTALL | re.MULTILINE)
    if not block:
        return []
    legs = []
    for raw in block.group(1).splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        parts = raw.strip('"').split("|")
        parts += [""] * (5 - len(parts))
        legs.append(tuple(parts[:5]))
    return legs


def test_the_leg_table_parses_and_matches_the_scripts_own_doc_leg_list():
    """Derived, not transcribed.

    This asserted `len(legs) >= 16` — a number copied out of the table, which went stale the
    moment a leg was legitimately removed (the duplicate `3-lite`, which made
    `test-matrix.sh 3` run the lite rehearsal twice). The invariant that actually matters is
    the one `check_doc_sync` enforces at runtime: LEGS and the script's own `doc_leg_ids`
    describe the same set. Comparing them here catches a half-applied edit without pinning a
    count that has to be maintained by hand.
    """
    legs = _legs()
    assert legs, "LEGS array parsed empty"

    source = _matrix_source()
    ids_line = re.search(r"local doc_leg_ids=\(([^)]*)\)", source)
    assert ids_line, "doc_leg_ids not found in check_doc_sync"
    documented = set(ids_line.group(1).split())

    assert {leg[0] for leg in legs} == documented, (
        f"LEGS and doc_leg_ids disagree: only in LEGS={ {leg[0] for leg in legs} - documented }, "
        f"only in doc_leg_ids={documented - {leg[0] for leg in legs}}"
    )


def test_every_leg_entry_has_all_five_fields():
    """id|stage|description|command|exit-contract. A short row silently loses its contract."""
    source = _matrix_source()
    block = re.search(r"^LEGS=\(\n(.*?)^\)", source, re.DOTALL | re.MULTILINE)
    assert block, "LEGS array not found in test-matrix.sh"
    short = [
        raw.strip()
        for raw in block.group(1).splitlines()
        if raw.strip()
        and not raw.strip().startswith("#")
        and len(raw.strip().strip('"').split("|")) != 5
    ]
    assert not short, f"LEGS entries are not id|stage|description|command|exit-contract: {short}"


def test_no_stage_writes_a_not_measured_placeholder():
    """THE regression guard. This exact string is what made three stages look like coverage."""
    source = _matrix_source()
    offenders = [
        line.strip()
        for line in source.splitlines()
        if "NOT-MEASURED" in line and "echo" in line and "REPORT_FILE" in line
    ]
    assert not offenders, (
        f"test-matrix.sh writes a NOT-MEASURED placeholder to the report: {offenders}. A leg "
        "must either run and report PASS/FAIL, or report SKIP with the WRAPPED SCRIPT'S OWN "
        "stated reason — never a generic 'future effort' line that reads the same whether the "
        "leg was genuinely unmeasurable or simply never wired up."
    )
    assert "execution is a separate, future effort" not in source, (
        "the deferred-execution placeholder text is back in test-matrix.sh"
    )


def test_the_placeholder_detector_actually_fires():
    """Must-fire control: the detector above must match the shape it is meant to catch."""
    synthetic = [
        '            echo "NOT-MEASURED  $id  $desc  (future effort)" >> "$REPORT_FILE"',
        '            echo "PASS  $id  $desc" >> "$REPORT_FILE"',
        "            # NOT-MEASURED is discussed in this comment but is not a write",
    ]
    fired = [
        line.strip()
        for line in synthetic
        if "NOT-MEASURED" in line and "echo" in line and "REPORT_FILE" in line
    ]
    assert len(fired) == 1, f"expected exactly the placeholder line to fire, got: {fired}"


def test_every_stage_runs_through_the_same_single_execution_path():
    """Stage-specific work is the precondition; the RUN is one shared code path.

    Two separate execution branches is how stage 1 ended up real and stages 2/3/4 did not.
    """
    source = _matrix_source()
    runs = re.findall(r'bash -c "\$cmd"', source)
    assert len(runs) == 1, (
        f'expected exactly ONE `bash -c "$cmd"` execution site in test-matrix.sh, found '
        f"{len(runs)}. A per-stage execution branch is what let three stages quietly not run."
    )
    # And it must sit AFTER the per-stage case block, i.e. every stage reaches it.
    case_end = source.find("esac", source.find('case "$stage" in'))
    run_at = source.find('bash -c "$cmd"')
    assert case_end != -1 and run_at > case_end, (
        "the execution site is inside the per-stage `case` block — it must follow it, so that "
        "every stage runs after its own precondition rather than some stages returning early"
    )


@pytest.mark.parametrize("leg", _legs(), ids=lambda leg: leg[0])
def test_every_leg_declares_a_known_exit_contract(leg: tuple[str, str, str, str, str]):
    leg_id, _stage, _desc, _cmd, contract = leg
    assert contract in KNOWN_CONTRACTS, (
        f"leg {leg_id} declares exit-contract '{contract}'; known contracts are "
        f"{sorted(KNOWN_CONTRACTS)}. Add the new one to run_leg()'s exit-code reading in the "
        "same change, or the leg's verdict will be misread."
    )


def _repo_path_tokens(cmd: str) -> list[str]:
    """Tokens in a leg command that name a path inside the repo.

    Path-like = contains a `/` or ends in .sh/.py. Deliberately not "every token": a leg such as
    `cd docs-site && npm run build`, whose only non-path tokens are real shell/npm words, and
    resolving an arbitrary shell pipeline is not this test's job.
    """
    tokens = shlex.split(cmd, comments=False, posix=True)
    # `VAR=value cmd ...`: the leading assignments are environment, not paths.
    while tokens and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[0], re.DOTALL):
        tokens.pop(0)
    return [
        t
        for t in tokens
        if not t.startswith("-")
        and "://" not in t
        # backend/venv/ is gitignored and environment-provided — absent in every fresh
        # checkout and in every git worktree (scripts/CLAUDE.md). Its absence is a local
        # setup condition, not a broken leg table.
        and not t.startswith("backend/venv/")
        and ("/" in t or t.endswith((".sh", ".py")))
    ]


def test_leading_variable_assignments_are_not_paths() -> None:
    cmd = 'OT_TEST_OUT_DIR="${OT_TEST_OUT_DIR:-$PWD/.test-matrix/out}/1.2" scripts/test/x.sh --a'
    assert _repo_path_tokens(cmd) == ["scripts/test/x.sh"]
    assert _repo_path_tokens("scripts/x.sh FOO=bar/baz") == ["scripts/x.sh", "FOO=bar/baz"]


@pytest.mark.parametrize("leg", _legs(), ids=lambda leg: leg[0])
def test_every_leg_command_references_only_existing_paths(leg: tuple[str, str, str, str, str]):
    """A leg naming a script that does not exist fails at run time with a shell error, not a
    verdict — and under the old deferred stages it would never even have been noticed."""
    leg_id, _stage, _desc, cmd, _contract = leg
    # run-backend-tests.sh cd-s into backend/, so its test paths are relative to there.
    roots = [REPO_ROOT, REPO_ROOT / "backend"] if "run-backend-tests.sh" in cmd else [REPO_ROOT]
    missing = [t for t in _repo_path_tokens(cmd) if not any((r / t).exists() for r in roots)]
    assert not missing, (
        f"leg {leg_id} references paths that do not exist: {missing} (command: {cmd})"
    )


def test_almost_every_leg_actually_invokes_a_repo_script():
    """Vacuity guard for the test above: if the path extraction stopped matching, every leg
    would trivially pass with an empty token list."""
    with_scripts = [
        leg_id
        for (leg_id, _s, _d, cmd, _c) in _legs()
        if any(t.endswith((".sh", ".py")) for t in _repo_path_tokens(cmd))
    ]
    legs = _legs()
    assert len(with_scripts) >= len(legs) - 1, (
        f"only {len(with_scripts)} of {len(legs)} legs name a repo script "
        f"({with_scripts}) — the path extraction has probably stopped matching, which would "
        "make the per-leg existence check pass on anything"
    )


def test_smoke_contract_is_declared_for_exactly_the_scripts_that_use_it():
    """The mapping must follow the scripts, not a guess.

    If a smoke script changes its exit convention (or a new leg wraps one), this fails rather
    than silently reporting that script's honest 'I could not measure this' as an operator abort.
    """
    declared_smoke = {
        cmd.strip() for (_id, _stage, _desc, cmd, contract) in _legs() if contract == "smoke"
    }
    assert declared_smoke == SMOKE_CONTRACT_SCRIPTS, (
        f"legs declaring the smoke contract are {sorted(declared_smoke)}, but the scripts that "
        f"actually use it are {sorted(SMOKE_CONTRACT_SCRIPTS)}"
    )

    for rel in sorted(SMOKE_CONTRACT_SCRIPTS):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert re.search(r"4\s+NOT MEASURED", text), (
            f"{rel} no longer documents `4 NOT MEASURED` in its exit-code header — either it "
            "changed convention (update the leg's exit-contract) or the header rotted"
        )


# --------------------------------------------------------------------------- #
# The shared exit-code lexicon
#
# 0 pass · 1 gate failed · 2 misuse · 3 precondition unmet · 4 operator abort.
# Every collapse of that into "non-zero means failed" has the same cost: an operator who
# declined a prompt, or a precondition nobody could have met, is recorded as a test that ran
# and found a regression. These pin the two places that used to do it.
# --------------------------------------------------------------------------- #

GUARDRAILS = REPO_ROOT / "scripts" / "release-tests" / "lib" / "guardrails.sh"
REHEARSE = REPO_ROOT / "scripts" / "release" / "65-rehearse.sh"


def test_a_declined_confirmation_is_an_abort_not_a_failure():
    """gr_confirmation_gate used to gr_die (exit 1) when the operator declined.

    So "I typed something other than I UNDERSTAND" propagated to release.sh's ledger and to
    test-matrix.sh's leg 3 as a FAILED rehearsal — a red result for a rehearsal that never ran.
    """
    source = GUARDRAILS.read_text(encoding="utf-8")
    gate = re.search(r"gr_confirmation_gate\(\)\s*\{.*?\n\}", source, re.DOTALL)
    assert gate, "gr_confirmation_gate not found in guardrails.sh"
    body = gate.group(0)
    assert "gr_abort" in body, (
        "the declined-confirmation branch no longer calls gr_abort — an operator abort would "
        "again be reported as a gate failure"
    )
    assert "gr_die" not in body, (
        f"gr_confirmation_gate still exits via gr_die (exit 1) somewhere: {body}"
    )
    # gr_abort's body interpolates ${GR_YELLOW}, so a `[^}]*` body match would stop at that brace;
    # match to the closing brace on its own line instead, whatever the layout.
    abort_defs = re.findall(r"^\s*gr_abort\(\)\s*\{.*?^\s*\}", source, re.DOTALL | re.MULTILINE)
    assert len(abort_defs) == 1, f"expected exactly one gr_abort definition, got {abort_defs}"
    abort_def = abort_defs
    assert "exit 4" in abort_def[0], (
        f"gr_abort does not exit 4 — the shared contract's operator-abort code: {abort_def[0]}"
    )


def _run_shell(snippet: str) -> tuple[int, str]:
    import subprocess

    proc = subprocess.run(
        ["bash", "-c", snippet],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin"},
    )
    return proc.returncode, (proc.stdout + proc.stderr).strip()


@pytest.mark.parametrize(
    ("fresh_rc", "upgrade_rc", "expected"),
    [
        (0, 0, 0),
        (1, 0, 1),
        (0, 1, 1),
        (3, 0, 3),
        (0, 3, 3),
        (4, 0, 4),
        (0, 4, 4),
        # An abort outranks a gate failure: if either half was aborted, the run did not
        # complete, so reporting "failed" would overstate what was measured.
        (1, 4, 4),
        (4, 3, 4),
    ],
)
def test_rehearse_preserves_the_exit_contract(fresh_rc: int, upgrade_rc: int, expected: int):
    """65-rehearse.sh's rc mapping, run for real with the REAL block extracted from the script.

    It used to be `[[ $fresh_rc -eq 0 && $upgrade_rc -eq 0 ]] || rc=1`, flattening abort and
    precondition into a gate failure for every caller above it.
    """
    source = REHEARSE.read_text(encoding="utf-8")
    block = re.search(r"^rc=0\n(?:if|\[\[).*?^fi$", source, re.DOTALL | re.MULTILINE)
    assert block, "the rc-mapping block was not found in 65-rehearse.sh"
    snippet = f"fresh_rc={fresh_rc}\nupgrade_rc={upgrade_rc}\n{block.group(0)}\nexit $rc\n"
    rc, out = _run_shell(snippet)
    assert rc == expected, (
        f"fresh_rc={fresh_rc} upgrade_rc={upgrade_rc} mapped to {rc}, expected {expected}: {out}"
    )


def test_the_matrix_reports_abort_and_blocked_separately_from_fail():
    """run_leg must not collapse standard-contract 3/4 into FAIL."""
    source = _matrix_source()
    assert 'contract" == "standard" && $leg_rc -eq 4' in source, (
        "test-matrix.sh no longer distinguishes a standard-contract operator abort from a FAIL"
    )
    assert 'contract" == "standard" && $leg_rc -eq 3' in source, (
        "test-matrix.sh no longer distinguishes a standard-contract unmet precondition from a FAIL"
    )
    for token in ("ABORT  $id", "BLOCKED  $id", "SKIP  $id", "FAIL  $id", "PASS  $id"):
        assert token in source, f"the report no longer emits a {token.split()[0]} line"


@pytest.mark.parametrize(
    ("rc_in", "skip_count", "expected"),
    [
        # The regression this exists for: every leg that ran passed, but a smoke leg reported
        # NOT MEASURED (exit 4). Before EXIT_NOT_MEASURED that exited 0, so a caller reading
        # only $? could not tell a fully measured matrix from one whose diar-native/gpu-scale/
        # lite legs never executed at all.
        (0, 1, 5),
        (0, 3, 5),
        # A real verdict is the more important one and must survive: never downgrade a failure
        # into "not measured".
        (1, 2, 1),
        (3, 1, 3),
        (4, 1, 4),
        # Nothing skipped -> an honest, fully measured pass stays 0.
        (0, 0, 0),
    ],
)
def test_not_measured_legs_do_not_exit_zero(rc_in: int, skip_count: int, expected: int):
    """A green matrix with skips must not produce a green EXIT CODE.

    Runs test-matrix.sh's REAL summary block rather than asserting a string is present in the
    file: a grep would pass against a block that computed the wrong code. `info` and the colour
    variables are stubbed because they are the only things the block needs from the rest of the
    script; SKIPPED_LEGS is populated so the reporting loop executes for real too.
    """
    source = _matrix_source()
    block = re.search(
        r"^    if \(\(\s*SKIP_COUNT > 0\s*\)\); then\n.*?^    fi$",
        source,
        re.DOTALL | re.MULTILINE,
    )
    assert block, (
        "the SKIP_COUNT summary block was not found in test-matrix.sh — if it was renamed or "
        "restructured, update this test rather than deleting it: it guards the NOT-MEASURED "
        "exit code from silently collapsing back to 0"
    )
    legs = " ".join(f'"leg{i}: reason"' for i in range(skip_count))
    snippet = (
        "info() { :; }\n"
        "YELLOW=''; NC=''\n"
        "EXIT_NOT_MEASURED=5\n"
        f"RC={rc_in}\n"
        f"SKIP_COUNT={skip_count}\n"
        f"declare -a SKIPPED_LEGS=({legs})\n"
        f"{block.group(0)}\n"
        "exit $RC\n"
    )
    rc, out = _run_shell(snippet)
    assert rc == expected, (
        f"RC={rc_in} with {skip_count} NOT-MEASURED leg(s) exited {rc}, expected {expected}. "
        f"A NOT-MEASURED run must never be indistinguishable from a measured pass: {out}"
    )


def test_the_doc_and_the_script_still_agree():
    """check_doc_sync's anchors are load-bearing; a doc edit must not silently break them.

    The anchor list is READ OUT OF THE SCRIPT rather than transcribed here. A hand-copied
    list is a third place to keep in sync, and it broke the first time an anchor was
    legitimately retired (`### Stage 3 — lite-mode full rehearsal`, when the duplicate
    `3-lite` leg was removed) — failing this test while `check_doc_sync` itself was green.
    """
    assert DOC.is_file(), f"{DOC} is missing — the anti-staleness check cannot run"
    doc = DOC.read_text(encoding="utf-8") + DOC_PROD.read_text(encoding="utf-8")

    source = _matrix_source()
    anchors = re.findall(r'grep -q(?:i)? "([^"]+)" "\$DOC(?:_PROD)?"', source)
    assert len(anchors) >= 6, f"check_doc_sync's doc anchors were not parsed: {anchors}"
    for anchor in anchors:
        assert re.search(re.escape(anchor), doc, re.IGNORECASE), (
            f"full-test-matrix.md lost the '{anchor}' anchor check_doc_sync greps for"
        )


@pytest.mark.parametrize(
    ("contract", "leg_rc", "expected_rc", "expected_word"),
    [
        # ⚠️ The collision this pins. Under `standard`, 4 is OPERATOR ABORT and 5 is
        # NOT MEASURED; under `smoke`, 4 is NOT MEASURED. Reading a standard-contract 4 as
        # "not measured" would report a declined `I UNDERSTAND` prompt as a test verdict, and
        # reading a 5 as a failure would report an honest "I could not measure this" as a
        # regression. run-dev-tests.sh (leg 2a, standard) returns 5.
        ("standard", 4, 4, "ABORT"),
        ("standard", 5, 0, "SKIP"),
        ("standard", 3, 3, "BLOCKED"),
        ("standard", 1, 1, "FAIL"),
        ("smoke", 4, 0, "SKIP"),
        ("smoke", 1, 1, "FAIL"),
    ],
)
def test_the_two_exit_contracts_are_read_separately(
    tmp_path: Path, contract: str, leg_rc: int, expected_rc: int, expected_word: str
):
    """Drive the REAL verdict block out of run_leg, one exit code at a time.

    Extracted rather than reimplemented: a test that restates the mapping passes against a
    script that has stopped implementing it, which is the failure mode this whole file exists
    for.
    """
    source = _matrix_source()
    start = source.index("    if [[ $leg_rc -eq 0 ]]; then")
    end = source.index("    return $EXIT_GATE\n", start) + len("    return $EXIT_GATE\n")
    verdict_block = source[start:end]

    report = tmp_path / "report.txt"
    log_file = tmp_path / "leg.log"
    log_file.write_text("something happened\nNOT MEASURED: the corpus is absent\n")

    snippet = (
        "info() { :; }\n"
        "GREEN=''; YELLOW=''; RED=''; NC=''\n"
        "EXIT_ABORT=4; EXIT_PRECONDITION=3; EXIT_GATE=1; EXIT_NOT_MEASURED=5\n"
        "SKIP_COUNT=0; declare -a SKIPPED_LEGS=()\n"
        "not_measured_reason() { grep -m1 -i 'not measured' \"$1\"; }\n"
        f'REPORT_FILE="{report}"\n'
        f'log_file="{log_file}"\n'
        f'contract="{contract}"; leg_rc={leg_rc}; elapsed=1; id="X"; desc="d"\n'
        "verdict() {\n" + verdict_block + "}\n"
        "verdict\n"
    )
    rc, out = _run_shell(snippet)
    assert rc == expected_rc, (
        f"contract={contract} leg_rc={leg_rc} returned {rc}, expected {expected_rc}: {out}"
    )
    written = report.read_text() if report.exists() else ""
    assert written.startswith(expected_word), (
        f"contract={contract} leg_rc={leg_rc} recorded {written!r}, expected a {expected_word} row"
    )


# ─────────────────────────────────────────── issue #900: a failed inter-leg cleanup must SPEAK


def _interleg_cleanup_block() -> str:
    """The stage-3 inter-leg cleanup loop, lifted verbatim from the real script."""
    source = _matrix_source()
    opener = "            local _clean_log _scenario\n"
    # The per-scenario loop ends at the `done` that follows the warn branch's closing `fi`.
    closer = "                fi\n            done\n"
    assert opener in source, (
        "the stage-3 inter-leg cleanup loop is gone or was reshaped; re-point this "
        "extractor at it rather than deleting these tests — a `--cleanup` whose output "
        "goes to /dev/null is issue #900 one layer up"
    )
    start = source.index(opener)
    assert closer in source[start:], "the extracted block has no recognisable end"
    end = source.index(closer, start) + len(closer)
    return source[start:end]


def test_a_failed_interleg_cleanup_is_reported_not_discarded(tmp_path: Path):
    """Closes #900's second half.

    ``gr_cleanup`` now fails when it finishes with stock-named containers still standing,
    and that message names both the leftovers and the command that clears them. This loop
    sent all three invocations to ``/dev/null 2>&1 || true``, so the whole diagnostic was
    thrown away and the only remaining symptom was the port check further down — whose
    remedy (``./opentr.sh stop``) is the *wrong* advice for this cause and sends the
    operator to look at the dev stack instead of the previous leg's residue.

    ``|| true`` itself is correct and must stay: one scenario having nothing to clean must
    not abort the pass. What must not be swallowed is the output.

    Driven by running the real block against stub scenario scripts, not by reading it — an
    earlier draft of this fix's sibling tests asserted on source text and was unfalsifiable.
    """
    scenarios = tmp_path / "scripts" / "release-tests"
    scenarios.mkdir(parents=True)
    for name in ("test-fresh-install", "test-upgrade", "test-lite-mode"):
        script = scenarios / f"{name}.sh"
        script.write_text(
            "#!/bin/bash\n"
            f'echo "cleanup did NOT remove these stock-named containers: {name}-marker"\n'
            "exit 1\n",
            encoding="utf-8",
        )
        script.chmod(0o755)

    snippet = (
        "set -uo pipefail\n"
        f'cd "{tmp_path}"\n'
        'info() { echo -e "$*" >&2; }\n'
        "YELLOW=''; NC=''\n"
        f'LEDGER_DIR="{tmp_path}/ledger"\n'
        "run() {\n" + _interleg_cleanup_block() + "}\n"
        "run\n"
    )
    rc, out = _run_shell(snippet)

    for name in ("test-fresh-install", "test-upgrade", "test-lite-mode"):
        assert f"{name}-marker" in out, (
            f"{name}'s cleanup failure was discarded. The next leg then fails its preflight "
            f"with no stated cause — the #900 incident, one layer up.\n{out}"
        )
    assert rc == 0, (
        "a scenario with nothing to clean now aborts the whole stage-3 precondition pass; "
        f"the `|| true` intent was lost.\n{out}"
    )


def test_a_clean_interleg_cleanup_stays_quiet(tmp_path: Path):
    """Must-stay-clean control: without it, "always warn" would satisfy the test above."""
    scenarios = tmp_path / "scripts" / "release-tests"
    scenarios.mkdir(parents=True)
    for name in ("test-fresh-install", "test-upgrade", "test-lite-mode"):
        script = scenarios / f"{name}.sh"
        script.write_text("#!/bin/bash\necho 'cleanup complete'\nexit 0\n", encoding="utf-8")
        script.chmod(0o755)

    snippet = (
        "set -uo pipefail\n"
        f'cd "{tmp_path}"\n'
        'info() { echo -e "$*" >&2; }\n'
        "YELLOW=''; NC=''\n"
        f'LEDGER_DIR="{tmp_path}/ledger"\n'
        "run() {\n" + _interleg_cleanup_block() + "}\n"
        "run\n"
    )
    rc, out = _run_shell(snippet)
    assert rc == 0, out
    assert "did not complete" not in out, f"a successful cleanup was reported as a problem: {out}"


# ─────────────────────────── the gated round: one pinned commit, one verdict file (REL-1)
#
# These run the REAL script inside a scratch git repository, so "dirty tree" and "wrong commit"
# are true states of a real checkout and no leg touches this host's stack.

_GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
# Replaced with `true` in the scratch copy so one leg can PASS without the repo's tooling.
_PASSING_LEG_CMD = "backend/venv/bin/python3 scripts/guards/audit-route-coverage.py --json"


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        [*_GIT, *args], cwd=root, capture_output=True, text=True, check=True, timeout=60
    )
    return done.stdout.strip()


def _scratch_repo(tmp_path: Path, *, drop_doc_text: str | None = None) -> Path:
    """A committed, clean copy of the dispatcher, its one library, its doc page and the workflow it reads."""
    root = tmp_path / "repo"
    (root / "scripts" / "lib").mkdir(parents=True)
    (root / "scripts" / "test").mkdir()
    (root / DOC.relative_to(REPO_ROOT)).parent.mkdir(parents=True)
    script = MATRIX.read_text(encoding="utf-8").replace(_PASSING_LEG_CMD, "true")
    (root / "scripts" / "test" / "test-matrix.sh").write_text(script, encoding="utf-8")
    for lib in ("stack-target.sh", "log.sh"):
        shutil.copy(REPO_ROOT / "scripts" / "lib" / lib, root / "scripts" / "lib")
    workflow = root / ".github" / "workflows" / "pre-commit.yml"
    workflow.parent.mkdir(parents=True)
    shutil.copy(REPO_ROOT / ".github" / "workflows" / "pre-commit.yml", workflow)
    doc = DOC.read_text(encoding="utf-8")
    if drop_doc_text is not None:
        assert drop_doc_text in doc, f"fixture is stale: {drop_doc_text!r} not in the doc"
        doc = doc.replace(drop_doc_text, "")
    (root / DOC.relative_to(REPO_ROOT)).write_text(doc, encoding="utf-8")
    shutil.copy(DOC_PROD, root / DOC_PROD.relative_to(REPO_ROOT))
    (root / ".gitignore").write_text(".test-matrix/\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "scratch")
    return root


def _matrix(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "scripts/test/test-matrix.sh", *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _status_rows(root: Path) -> list[list[str]]:
    files = sorted((root / ".test-matrix").glob("*/status.tsv"))
    assert len(files) == 1, f"expected one run directory with a status.tsv, found {files}"
    return [line.split("\t") for line in files[0].read_text(encoding="utf-8").splitlines()]


def test_a_dry_run_lists_the_pre_push_leg_and_the_dependency_audit_leg():
    done = subprocess.run(
        ["bash", "scripts/test/test-matrix.sh", "--dry-run", "1"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert re.search(
        r"^\[dry-run\] 1\.1b .*scripts/dev/safe-precommit\.sh run --all-files --hook-stage pre-push",
        done.stderr,
        re.MULTILINE,
    ), done.stderr
    assert re.search(
        r"^\[dry-run\] 1\.9 .*python3 scripts/security/dependency-audit\.py",
        done.stderr,
        re.MULTILINE,
    ), done.stderr
    assert re.search(
        r"^\[dry-run\] 1\.10 .*scripts/test/run-backend-tests\.sh --throwaway-db "
        r"tests/integration/test_migrations\.py -m integration",
        done.stderr,
        re.MULTILINE,
    ), done.stderr


@pytest.mark.parametrize(
    "missing_row",
    [
        pytest.param(
            "| 1b | `scripts/dev/safe-precommit.sh run --all-files --hook-stage pre-push`",
            id="1.1b",
        ),
        pytest.param("| 9 | `python3 scripts/security/dependency-audit.py`", id="1.9"),
        pytest.param("| 10 | `scripts/test/run-backend-tests.sh --throwaway-db", id="1.10"),
        pytest.param("| 11 | `deploy/helm/tests/static.sh`", id="1.11"),
    ],
)
def test_a_leg_with_no_doc_row_still_fails_the_run(tmp_path: Path, missing_row: str):
    """The doc-sync check must see the new legs: dropping a doc row is a gate failure.

    Control: the unmodified scratch copy lists every leg and exits 0.
    """
    control = _matrix(_scratch_repo(tmp_path / "ok"), "--list")
    assert control.returncode == 0, control.stderr
    assert "1.1b" in control.stdout and "1.9" in control.stdout, control.stdout

    doc = DOC.read_text(encoding="utf-8")
    row = next(line for line in doc.splitlines() if line.startswith(missing_row))
    broken = _matrix(_scratch_repo(tmp_path / "broken", drop_doc_text=row + "\n"), "--list")
    assert broken.returncode == 1, broken.stderr
    assert "anti-staleness" in broken.stderr


def test_expect_head_with_a_wrong_commit_exits_3_and_runs_no_leg(tmp_path: Path):
    root = _scratch_repo(tmp_path)
    done = _matrix(root, "--only", "1.8", "--expect-head", "0" * 40)
    assert done.returncode == 3, done.stderr
    assert "expect-head" in done.stderr
    assert not (root / ".test-matrix").exists(), "a leg (or its ledger) ran despite the refusal"


def test_expect_head_with_a_dirty_tree_exits_3_and_runs_no_leg(tmp_path: Path):
    root = _scratch_repo(tmp_path)
    head = _git(root, "rev-parse", "HEAD")
    (root / "stray.txt").write_text("uncommitted\n", encoding="utf-8")
    done = _matrix(root, "--only", "1.8", "--expect-head", head)
    assert done.returncode == 3, done.stderr
    assert "dirty" in done.stderr
    assert not (root / ".test-matrix").exists(), "a leg (or its ledger) ran despite the refusal"


def test_expect_head_on_the_pinned_clean_commit_runs_and_names_the_commit(tmp_path: Path):
    """Control for the two refusals above: the same call passes when tree and commit match."""
    root = _scratch_repo(tmp_path)
    head = _git(root, "rev-parse", "HEAD")
    done = _matrix(root, "--only", "1.8", "--expect-head", head[:12])
    assert done.returncode == 0, done.stderr
    [row] = _status_rows(root)
    assert row[:3] == ["1.8", "PASS", head]
    assert row[3].isdigit()


def test_status_tsv_has_one_line_per_leg_and_a_red_leg_is_not_retried(tmp_path: Path):
    """Stage 1 in a scratch repo: every leg but 1.8 names a script that is not there, so it is
    red. Each leg appears exactly once, with the verdict word the report uses."""
    root = _scratch_repo(tmp_path)
    head = _git(root, "rev-parse", "HEAD")
    done = _matrix(root, "1", "--expect-head", head)
    assert done.returncode == 1, done.stderr
    rows = _status_rows(root)
    stage1 = [
        *("1.1", "1.1b", "1.1e-lint", "1.1e-test", "1.1e-doc"),
        *("1.2", "1.6", "1.8", "1.9", "1.10", "1.11"),
    ]
    # The 1.1e-* legs run in the background, so their lines land whenever they end; each leg is
    # still one line.
    assert sorted(r[0] for r in rows) == sorted(stage1) and len(rows) == len(stage1)
    assert all(len(r) == 4 and r[2] == head and r[3].isdigit() for r in rows), rows
    assert {r[0]: r[1] for r in rows}["1.8"] == "PASS"
    assert {r[1] for r in rows if r[0] != "1.8"} == {"FAIL"}


def test_an_aborted_leg_is_written_to_status_tsv_as_abort(tmp_path: Path):
    """Stage 3 without --yes never starts; the verdict file still says so, not nothing."""
    root = _scratch_repo(tmp_path)
    done = _matrix(root, "--only", "3")
    assert done.returncode == 4, done.stderr
    [row] = _status_rows(root)
    assert row[:2] == ["3", "ABORT"]


@pytest.mark.parametrize("leg", ["1.3", "1.4", "1.5", "1.7"])
def test_a_removed_stage_1_leg_names_the_hook_that_runs_its_check(leg: str):
    """`--only 1.4` must say where the check went, not "unknown leg" and not run something else."""
    done = subprocess.run(
        ["bash", "scripts/test/test-matrix.sh", "--dry-run", "--only", leg],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 2, done.stderr
    assert f"leg {leg} was removed" in done.stderr and "hook" in done.stderr


def test_stage_1_runs_each_check_once():
    """The two hook legs cover what the standalone legs used to repeat: no leg runs the docs build,
    the frontend check, the backend audit or the version check a second time, and 1.1 skips the
    commit-stage hooks that 1.1b supersedes."""
    cmds = {leg[0]: leg[3] for leg in _legs() if leg[1] == "1"}
    for repeated in (
        "docs-site",
        "frontend-check.sh",
        "audit-tests.py",
        "check-version-consistency",
    ):
        assert not [i for i, c in cmds.items() if repeated in c], repeated
    assert "SKIP=" in cmds["1.1"] and "OT_SUPERSEDED_COMMIT_HOOKS" in cmds["1.1"]
    assert "--hook-stage pre-push" in cmds["1.1b"]
