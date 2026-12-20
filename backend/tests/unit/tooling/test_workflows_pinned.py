"""Workflow supply-chain hygiene: every action SHA-pinned, token permissions declared.

A `uses: owner/action@v7` tag can be re-pointed by whoever controls that repository, and a
workflow without a `permissions:` block inherits the repository default token scope. Both are
checked statically here so a new or edited workflow cannot regress either.

Rules, per workflow file:
  * every `uses:` of a remote action is `@<40 hex>` followed by a `# vX.Y.Z` comment
    (local `./` actions and `docker://...@sha256:` references are exempt);
  * a top-level `permissions:` mapping exists;
  * `pull_request_target` is absent unless listed in PULL_REQUEST_TARGET_JUSTIFIED.

FENCED lists workflows whose fixes are owned by another change set and land later. The test
is a ratchet: it fails when a fenced file is already compliant, so the entry must be deleted
the moment the file is fixed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

WORKFLOWS_DIR = Path(__file__).resolve().parents[4] / ".github" / "workflows"
ACTIONS_DIR = WORKFLOWS_DIR.parent / "actions"

FENCED: dict[str, str] = {
    "docker-publish.yml": "retired stub owned by the release workstream; its top-level "
    "permissions block lands after the release",
}

# workflow filename -> why `pull_request_target` (runs with a write token on fork PRs) is safe.
PULL_REQUEST_TARGET_JUSTIFIED: dict[str, str] = {}

_USES_RE = re.compile(
    r"""^\s*(?:-\s+)?["']?uses["']?\s*:\s*(?:&\S+\s+)?["']?(?P<ref>[^\s"'#]+)["']?\s*(?P<comment>#.*)?$"""
)
_USES_KEY_RE = re.compile(r"""^\s*(?:-\s+)?["']?uses["']?\s*:""")
_PINNED_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
_VERSION_COMMENT_RE = re.compile(r"^#\s*v\d+(\.\d+){0,2}\b")


def _is_exempt(ref: str) -> bool:
    return ref.startswith("./") or (ref.startswith("docker://") and "@sha256:" in ref)


def _parsed_uses(doc: dict[object, object]) -> list[str]:
    """Every `uses` value in the parsed document (job-level and step-level).

    A step reused through a YAML alias (`- *anchor`) is the same object as the anchored step, and
    its `uses` is written on one line only, so it is counted once, the way the line scan sees it.
    """
    refs: list[str] = []
    seen: set[int] = set()
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict):
        return refs
    for job in jobs.values():
        if not isinstance(job, dict):
            continue
        if isinstance(job.get("uses"), str):
            refs.append(job["uses"])
        steps = job.get("steps")
        for step in steps if isinstance(steps, list) else []:
            if (
                isinstance(step, dict)
                and isinstance(step.get("uses"), str)
                and id(step) not in seen
            ):
                seen.add(id(step))
                refs.append(step["uses"])
    return refs


def _line_violations(path: Path, text: str) -> tuple[list[str], int]:
    """Pin/comment violations from a line scan, plus how many `uses` keys it saw."""
    found: list[str] = []
    line_refs = 0
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not _USES_KEY_RE.match(line):
            continue
        line_refs += 1
        m = _USES_RE.match(line)
        if not m:
            found.append(f"{path.name}:{lineno}: uses value is not on the same line, cannot verify")
            continue
        if _is_exempt(m.group("ref")):
            continue
        if not _PINNED_RE.match(m.group("ref")):
            found.append(f"{path.name}:{lineno}: not pinned to a 40-hex commit: {m.group('ref')}")
        elif not _VERSION_COMMENT_RE.match(m.group("comment") or ""):
            found.append(f"{path.name}:{lineno}: pinned ref has no '# vX.Y.Z' comment")

    return found, line_refs


def violations(path: Path) -> list[str]:
    """Return human-readable hygiene violations for one workflow file."""
    text = path.read_text()
    found, line_refs = _line_violations(path, text)
    doc = yaml.safe_load(text)
    if not isinstance(doc, dict):
        return [*found, f"{path.name}: does not parse to a mapping"]

    parsed = _parsed_uses(doc)
    if len(parsed) != line_refs:
        found.append(
            f"{path.name}: {len(parsed)} parsed uses vs {line_refs} found line by line "
            "(flow-style or otherwise unusual spelling)"
        )
    for ref in parsed:
        if not _is_exempt(ref) and not _PINNED_RE.match(ref):
            found.append(f"{path.name}: parsed uses not pinned to a 40-hex commit: {ref}")

    if not isinstance(doc.get("permissions"), dict):
        found.append(f"{path.name}: no top-level permissions mapping (use `permissions: {{}}`)")
    jobs = doc.get("jobs")
    for job_id, job in jobs.items() if isinstance(jobs, dict) else []:
        if (
            isinstance(job, dict)
            and "permissions" in job
            and not isinstance(job["permissions"], dict)
        ):
            found.append(
                f"{path.name}: job {job_id} permissions must be a mapping, not {job['permissions']!r}"
            )
    # PyYAML (YAML 1.1) parses the bare key `on` as boolean True.
    triggers = doc.get("on", doc.get(True))
    if isinstance(triggers, dict | list) and "pull_request_target" in triggers:
        if path.name not in PULL_REQUEST_TARGET_JUSTIFIED:
            found.append(f"{path.name}: pull_request_target without a justification")
    elif triggers == "pull_request_target" and path.name not in PULL_REQUEST_TARGET_JUSTIFIED:
        found.append(f"{path.name}: pull_request_target without a justification")
    return found


def action_violations(path: Path) -> list[str]:
    """Pin violations for one composite action.yml (no permissions: a composite has none)."""
    text = path.read_text()
    found, line_refs = _line_violations(path, text)
    doc = yaml.safe_load(text)
    steps = doc.get("runs", {}).get("steps") if isinstance(doc, dict) else None
    parsed = [
        s["uses"] for s in steps or [] if isinstance(s, dict) and isinstance(s.get("uses"), str)
    ]
    if len(parsed) != line_refs:
        found.append(f"{path.parent.name}: {len(parsed)} parsed uses vs {line_refs} line by line")
    for ref in parsed:
        if not _is_exempt(ref) and not _PINNED_RE.match(ref):
            found.append(f"{path.parent.name}: parsed uses not pinned to a 40-hex commit: {ref}")
    return found


def action_files(directory: Path) -> list[Path]:
    return sorted([*directory.glob("*/action.yml"), *directory.glob("*/action.yaml")])


def workflow_files(directory: Path) -> list[Path]:
    return sorted([*directory.glob("*.yml"), *directory.glob("*.yaml")])


def check_directory(directory: Path, fenced: dict[str, str]) -> list[str]:
    """Violations in `directory`, excluding fenced files; plus ratchet failures for fenced ones."""
    problems: list[str] = []
    for path in workflow_files(directory):
        found = violations(path)
        if path.name in fenced:
            if not found:
                problems.append(f"{path.name}: already compliant, remove it from FENCED")
        else:
            problems.extend(found)
    for name in fenced:
        if not (directory / name).is_file():
            problems.append(f"{name}: listed in FENCED but does not exist, remove it")
    return problems


def test_repository_workflows_are_pinned_and_least_privilege() -> None:
    assert workflow_files(WORKFLOWS_DIR), "no workflows found: the test would pass vacuously"
    assert check_directory(WORKFLOWS_DIR, FENCED) == []


def test_composite_actions_are_pinned() -> None:
    files = action_files(ACTIONS_DIR)
    assert files, "no composite actions found: the test would pass vacuously"
    assert [v for f in files for v in action_violations(f)] == []


def test_action_detector_flags_unpinned_and_uncommented_uses(tmp_path: Path) -> None:
    good = (
        "name: x\nruns:\n  using: composite\n  steps:\n"
        "    - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1\n"
    )
    path = tmp_path / "a" / "action.yml"
    path.parent.mkdir()
    path.write_text(good)
    assert action_violations(path) == []
    path.write_text(good.replace("3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1", "v7"))
    assert any("not pinned" in f for f in action_violations(path))
    path.write_text(good.replace("  # v7.0.1", ""))
    assert any("no '# vX.Y.Z' comment" in f for f in action_violations(path))


@pytest.mark.parametrize("name", sorted(FENCED))
def test_fenced_entries_have_a_reason(name: str) -> None:
    assert FENCED[name].strip()


@pytest.mark.parametrize(
    "name",
    [
        "pre-commit.yml",
        "deploy-docs.yml",
        "seam-guard.yml",
        "security-scan.yml",
        "label-from-template.yml",
    ],
)
def test_hardened_workflows_are_strictly_clean(name: str) -> None:
    assert violations(WORKFLOWS_DIR / name) == []


_GOOD = """\
name: x
on:
  push:
permissions: {}
jobs:
  j:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1
      - uses: ./.github/actions/local
"""


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "w.yml"
    path.write_text(body)
    return path


def test_detector_accepts_a_compliant_workflow(tmp_path: Path) -> None:
    assert violations(_write(tmp_path, _GOOD)) == []


def test_a_step_reused_through_a_yaml_alias_is_counted_once(tmp_path: Path) -> None:
    anchored = _GOOD.replace(
        "      - uses: actions/checkout", "      - &co\n        uses: actions/checkout"
    )
    reused = anchored + "  k:\n    runs-on: ubuntu-latest\n    steps:\n      - *co\n"
    assert violations(_write(tmp_path, reused)) == []
    unpinned = reused.replace("3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1", "v7")
    assert any("not pinned" in f for f in violations(_write(tmp_path, unpinned)))


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda s: s.replace("3d3c42e5aac5ba805825da76410c181273ba90b1  # v7.0.1", "v7"),
            "not pinned",
        ),
        (lambda s: s.replace("  # v7.0.1", ""), "no '# vX.Y.Z' comment"),
        (lambda s: s.replace("permissions: {}\n", ""), "no top-level permissions"),
        (lambda s: s.replace("  push:", "  pull_request_target:"), "pull_request_target"),
    ],
)
def test_detector_flags_each_violation(
    tmp_path: Path, mutate: Callable[[str], str], expected: str
) -> None:
    found = violations(_write(tmp_path, mutate(_GOOD)))
    assert any(expected in f for f in found), found


_PLANTS = [
    ("      - {uses: actions/checkout@v7}\n", "parsed uses"),
    ('      - "uses": actions/checkout@v7\n', "not pinned"),
    ("      - uses : actions/checkout@v7\n", "not pinned"),
    ("      - uses:\n          actions/checkout@v7\n", "not on the same line"),
]


@pytest.mark.parametrize(("plant", "expected"), _PLANTS)
def test_detector_catches_unusual_uses_spellings(tmp_path: Path, plant: str, expected: str) -> None:
    found = violations(_write(tmp_path, _GOOD + plant))
    assert any(expected in f for f in found), found


def test_detector_rejects_string_permissions(tmp_path: Path) -> None:
    job_level = _GOOD.replace(
        "    runs-on: ubuntu-latest\n", "    runs-on: ubuntu-latest\n    permissions: write-all\n"
    )
    assert any("job j permissions" in f for f in violations(_write(tmp_path, job_level)))
    top_level = _GOOD.replace("permissions: {}", "permissions: read-all")
    assert any("top-level permissions" in f for f in violations(_write(tmp_path, top_level)))


#: Workflow -> the jobs that must own a Postgres service (the server the shipped stack runs).
POSTGRES_JOBS = {
    # The sharded suite, its collection proof and the FIPS re-run each own a Postgres.
    "pre-commit.yml": {"backend-test-shard", "backend-shard-proof", "backend-fips-tests"},
    # The schema-integrity job sat on postgres:16, a major behind the stack (CTR-3).
    "release-validate.yml": {"schema"},
}


@pytest.mark.parametrize("workflow", sorted(POSTGRES_JOBS))
def test_ci_postgres_matches_the_shipped_compose_image(workflow: str) -> None:
    compose = yaml.safe_load((WORKFLOWS_DIR.parents[1] / "docker-compose.yml").read_text())
    shipped = compose["services"]["postgres"]["image"]
    ci = yaml.safe_load((WORKFLOWS_DIR / workflow).read_text())
    tested = {
        name: job["services"]["postgres"]["image"]
        for name, job in ci["jobs"].items()
        if "postgres" in job.get("services", {})
    }
    assert POSTGRES_JOBS[workflow] <= set(tested), tested
    assert set(tested.values()) == {shipped}, tested


def test_ratchet_fails_when_a_fenced_file_is_compliant(tmp_path: Path) -> None:
    _write(tmp_path, _GOOD)
    assert check_directory(tmp_path, {"w.yml": "reason"}) == [
        "w.yml: already compliant, remove it from FENCED"
    ]


def timeout_violations(path: Path) -> list[str]:
    """Jobs with no ``timeout-minutes``; a reusable-workflow call (``uses``) cannot take one.

    The default is 360 minutes, so a hung step holds a runner for six hours
    (https://docs.github.com/en/actions/writing-workflows/workflow-syntax-for-github-actions#jobsjob_idtimeout-minutes;
    the keywords a ``jobs.<job_id>.uses`` call accepts do not include it).
    """
    doc = yaml.safe_load(path.read_text())
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    return [
        f"{path.name}: job {job_id} has no timeout-minutes"
        for job_id, job in (jobs.items() if isinstance(jobs, dict) else [])
        if isinstance(job, dict) and "uses" not in job and "timeout-minutes" not in job
    ]


def test_every_workflow_job_has_a_timeout() -> None:
    assert [v for f in workflow_files(WORKFLOWS_DIR) for v in timeout_violations(f)] == []


def test_timeout_detector_flags_a_job_without_one(tmp_path: Path) -> None:
    assert timeout_violations(_write(tmp_path, _GOOD)) == ["w.yml: job j has no timeout-minutes"]
    bounded = _GOOD.replace("    runs-on:", "    timeout-minutes: 5\n    runs-on:")
    assert timeout_violations(_write(tmp_path, bounded)) == []
    call = "name: x\non: push\npermissions: {}\njobs:\n  c:\n    uses: ./.github/workflows/o.yml\n"
    assert timeout_violations(_write(tmp_path, call)) == []


_PR_EXPRESSION_RE = re.compile(
    r"github\.event_name\s*[!=]=\s*'pull_request'|github\.event\.pull_request\b"
)


def dead_event_branches(path: Path) -> list[str]:
    """Expressions that test for ``pull_request`` in a workflow that does not listen to it.

    Such a branch can never be taken (the event that would make it true never starts the
    workflow), so it only misleads the reader about when the workflow runs.
    """
    text = path.read_text()
    doc = yaml.safe_load(text)
    triggers = doc.get("on", doc.get(True)) if isinstance(doc, dict) else None
    listens = (
        "pull_request" in triggers
        if isinstance(triggers, dict | list)
        else triggers == "pull_request"
    )
    if listens:
        return []
    return [
        f"{path.name}:{n}: tests for pull_request, which this workflow does not listen to"
        for n, line in enumerate(text.splitlines(), start=1)
        if not line.lstrip().startswith("#") and _PR_EXPRESSION_RE.search(line)
    ]


def test_no_workflow_tests_for_an_event_it_does_not_listen_to() -> None:
    assert [v for f in workflow_files(WORKFLOWS_DIR) for v in dead_event_branches(f)] == []


def test_dead_event_detector_flags_a_pull_request_branch(tmp_path: Path) -> None:
    dead = _GOOD.replace(
        "    runs-on:", "    if: github.event_name != 'pull_request'\n    runs-on:"
    )
    assert dead_event_branches(_write(tmp_path, dead)) == [
        "w.yml:7: tests for pull_request, which this workflow does not listen to"
    ]
    assert dead_event_branches(_write(tmp_path, dead.replace("  push:", "  pull_request:"))) == []
