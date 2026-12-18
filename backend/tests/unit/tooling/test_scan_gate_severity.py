"""The scan gate fails on HIGH and CRITICAL findings that have a published fix (DEP-6, ruling R2).

The scanner legs run against a stub ``trivy``/``grype`` on PATH that writes a fixture report, so
the verdict logic of ``scripts/lib/scan-trivy.sh`` and ``scan-grype.sh`` is the real one. Three
outcomes stay apart: 0 clean, 1 findings, 2 could not scan. Docs: Trivy ``--ignore-unfixed`` and
severity filtering (https://trivy.dev/docs/latest/guide/configuration/filtering/), Grype
``--only-fixed`` (the ``fix.state`` field of its JSON).
"""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
LIB = ROOT / "scripts" / "lib"

PRELUDE = f"""
set -uo pipefail
print_header() {{ :; }}; print_info() {{ :; }}; print_success() {{ :; }}
print_warning() {{ :; }}; print_error() {{ echo "$*" >&2; }}
EXIT_COULD_NOT_SCAN=2
SCRIPT_DIR="{ROOT / "scripts"}"
. "{LIB}/scan-verdict.sh"
. "{LIB}/scan-trivy.sh"
. "{LIB}/scan-grype.sh"
FAIL_ON_FIXABLE_HIGH=true; SEVERITY_THRESHOLD=MEDIUM
"""


def _trivy(*vulns: tuple[str, str]) -> dict:
    return {
        "SchemaVersion": 2,
        "ArtifactName": "img",
        "Results": [
            {
                "Vulnerabilities": [
                    {
                        "VulnerabilityID": f"CVE-2026-{i}",
                        "Severity": sev,
                        "FixedVersion": "1.2.3" if state == "fixed" else "",
                    }
                    for i, (sev, state) in enumerate(vulns, 1000)
                ]
            }
        ],
    }


def _grype(*vulns: tuple[str, str]) -> dict:
    return {
        "matches": [
            {"vulnerability": {"id": f"CVE-2026-{i}", "severity": sev, "fix": {"state": state}}}
            for i, (sev, state) in enumerate(vulns, 1000)
        ]
    }


def _run(tmp_path: Path, tool: str, report: dict | None, call: str) -> int:
    """Run ``call`` with a stub ``tool`` that writes ``report`` (or fails when it is None)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fixture = tmp_path / "fixture.json"
    fixture.write_text(json.dumps(report or {}), encoding="utf-8")
    stub = bin_dir / tool
    flag = "--output" if tool == "trivy" else "--file"
    stub.write_text(
        textwrap.dedent(
            f"""\
            #!/bin/bash
            [ "{"fail" if report is None else "ok"}" = ok ] || exit 3

            out=""
            while [ $# -gt 0 ]; do
              case "$1" in {flag}) out="$2"; shift;; esac
              shift
            done
            [ -n "$out" ] && cp "{fixture}" "$out"
            exit 0
            """
        ),
        encoding="utf-8",
    )
    stub.chmod(0o755)
    script = f"{PRELUDE}\nOUTPUT_DIR='{tmp_path}'\n{call}\n"
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path)}
    done = subprocess.run(["/bin/bash", "-c", script], env=env, capture_output=True, check=False)
    return done.returncode


def _trivy_call() -> str:
    return "scan_trivy_in_cache img comp"


def _grype_call() -> str:
    return f"VEX_DIR='{ROOT / 'security' / 'vex'}'; scan_grype img comp ''"


CASES = [
    ("one fixable HIGH", [("HIGH", "fixed")], 1),
    ("one fixable CRITICAL", [("CRITICAL", "fixed")], 1),
    ("an unfixed HIGH and CRITICAL", [("HIGH", "none"), ("CRITICAL", "none")], 0),
    ("only MEDIUM, fixable", [("MEDIUM", "fixed")], 0),
    ("nothing", [], 0),
]


@pytest.mark.parametrize(("name", "vulns", "expected"), CASES, ids=[c[0] for c in CASES])
def test_trivy_leg_gates_on_fixable_high_and_critical(
    tmp_path: Path, name: str, vulns: list[tuple[str, str]], expected: int
) -> None:
    assert _run(tmp_path, "trivy", _trivy(*vulns), _trivy_call()) == expected, name


@pytest.mark.parametrize(("name", "vulns", "expected"), CASES, ids=[c[0] for c in CASES])
def test_grype_leg_gates_on_fixable_high_and_critical(
    tmp_path: Path, name: str, vulns: list[tuple[str, str]], expected: int
) -> None:
    grype = [(s.capitalize(), "fixed" if f == "fixed" else "not-fixed") for s, f in vulns]
    assert _run(tmp_path, "grype", _grype(*grype), _grype_call()) == expected, name


def test_a_scanner_that_fails_is_could_not_scan_not_clean(tmp_path: Path) -> None:
    assert _run(tmp_path, "trivy", None, _trivy_call()) == 2
    assert _run(tmp_path, "grype", None, _grype_call()) == 2


def test_ci_scans_each_image_once_and_the_script_holds_the_gate() -> None:
    """One Trivy scan per image: the SARIF is converted from the script's own JSON report.

    Docs: ``trivy convert --format sarif RESULT_JSON``
    (https://trivy.dev/docs/latest/guide/references/configuration/cli/trivy_convert/).
    """
    root = ROOT / ".github"
    action = (root / "actions" / "trivy-report-gate" / "action.yml").read_text("utf-8")
    workflow = (root / "workflows" / "security-scan.yml").read_text("utf-8")
    assert "image-ref" not in action + workflow, "a Trivy action scan of the image"
    assert "aquasecurity/trivy-action" not in action
    assert "trivy convert" in action
    assert "--format sarif" in action
    assert "exit-code" not in action, "the gate decision stays in security-scan.sh"
    scan = workflow.index('./scripts/security/security-scan.sh "$COMPONENT"')
    assert scan < workflow.index("uses: ./.github/actions/trivy-report-gate")


def _repo_scan_gates() -> list[str]:
    """The ``dependency-scan`` steps that fail the job (``exit-code: "1"``), one text per step."""
    wf = (ROOT / ".github" / "workflows" / "security-scan.yml").read_text("utf-8")
    job = wf[wf.index("\n  dependency-scan:") : wf.index("\n  dependency-audit:")]
    steps = job.split("\n      - name:")[1:]
    return [s for s in steps if 'exit-code: "1"' in s]


def test_the_repo_scan_gates_on_fixable_high_and_critical() -> None:
    """trivy-action README: ``severity`` picks the findings, ``ignore-unfixed`` drops unfixed ones."""
    gates = _repo_scan_gates()
    assert len(gates) == 2, "expected one fs gate and one config gate"
    for gate in gates:
        assert 'severity: "CRITICAL,HIGH"' in gate, gate
    fs_gate = next(g for g in gates if 'scan-type: "fs"' in g)
    assert "ignore-unfixed: true" in fs_gate
