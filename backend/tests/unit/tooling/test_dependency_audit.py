"""scripts/security/dependency-audit.py: what blocks, what an allowlist entry may and may not do.

The parsers get the real report shapes (npm audit --json, pip-audit -f json). Each must-fire case
has a clean twin, so a parser that returned nothing for everything could not pass.
"""

from __future__ import annotations

import datetime
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[4]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "dependency_audit_under_test", ROOT / "scripts" / "security" / "dependency-audit.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


audit = _load()
TODAY = datetime.date(2026, 12, 13)

NPM_REPORT = {
    "vulnerabilities": {
        "cross-spawn": {
            "via": [
                {
                    "name": "cross-spawn",
                    "severity": "critical",
                    "title": "Command injection",
                    "url": "https://github.com/advisories/GHSA-w3gc-668g-rf8f",
                    "range": "7.0.0 - 7.1.0",
                }
            ]
        },
        "terser": {
            "via": [
                {
                    "name": "terser",
                    "severity": "moderate",
                    "title": "sourcemap leak",
                    "url": "https://github.com/advisories/GHSA-6jpm-p5cq-9q44",
                    "range": "<5.51.3",
                }
            ]
        },
        # npm lists a parent that merely depends on the vulnerable package as a string entry.
        "execa": {"via": ["cross-spawn"], "severity": "critical"},
    }
}

PIP_REPORT = {
    "dependencies": [
        {
            "name": "filelock",
            "version": "4.2.12",
            "vulns": [
                {
                    "id": "CVE-2026-144386",
                    "aliases": ["GHSA-aaaa-bbbb-cccc"],
                    "fix_versions": ["4.3.0"],
                }
            ],
        },
        {"name": "idna", "version": "3.20", "vulns": []},
    ]
}


def test_npm_blocks_at_or_above_threshold_and_names_the_advisory() -> None:
    found = audit.parse_npm_audit(NPM_REPORT, "frontend", "high")
    assert [(f.package, f.advisory, f.severity) for f in found] == [
        ("cross-spawn", "GHSA-w3gc-668g-rf8f", "critical")
    ]


def test_npm_lower_threshold_also_reports_moderate() -> None:
    found = audit.parse_npm_audit(NPM_REPORT, "frontend", "moderate")
    assert {f.package for f in found} == {"cross-spawn", "terser"}


def test_npm_cascade_entries_are_not_findings() -> None:
    assert all(f.package != "execa" for f in audit.parse_npm_audit(NPM_REPORT, "frontend", "low"))


def test_npm_report_without_vulnerabilities_key_is_unavailable_not_clean() -> None:
    with pytest.raises(audit.AuditUnavailableError):
        audit.parse_npm_audit({"error": {"code": "ENOLOCK"}}, "frontend", "high")


def test_pip_every_vulnerability_blocks_and_prefers_the_ghsa_id() -> None:
    found = audit.parse_pip_audit(PIP_REPORT, "backend/requirements.txt")
    assert [(f.package, f.advisory) for f in found] == [("filelock", "GHSA-aaaa-bbbb-cccc")]
    assert "4.3.0" in found[0].detail


def test_pip_report_without_dependencies_key_is_unavailable() -> None:
    with pytest.raises(audit.AuditUnavailableError):
        audit.parse_pip_audit({}, "backend/requirements.txt")


def _entry(advisory: str, expires: datetime.date, package: str = "cross-spawn") -> object:
    return audit.AllowEntry(advisory, "npm", package, "dev-server only", expires)


def test_live_allowlist_entry_suppresses_exactly_its_finding() -> None:
    findings = audit.parse_npm_audit(NPM_REPORT, "frontend", "moderate")
    entry = _entry("GHSA-w3gc-668g-rf8f", datetime.date(2027, 1, 1))
    blocking, expired, unused = audit.apply_allowlist(findings, [entry], TODAY)
    assert [f.package for f in blocking] == ["terser"]
    assert expired == [] and unused == []


def test_expired_entry_does_not_suppress_and_is_reported() -> None:
    findings = audit.parse_npm_audit(NPM_REPORT, "frontend", "high")
    entry = _entry("GHSA-w3gc-668g-rf8f", datetime.date(2026, 12, 12))
    blocking, expired, _ = audit.apply_allowlist(findings, [entry], TODAY)
    assert len(blocking) == 1 and expired == [entry]


def test_entry_for_another_package_or_advisory_suppresses_nothing() -> None:
    findings = audit.parse_npm_audit(NPM_REPORT, "frontend", "high")
    other = _entry("GHSA-w3gc-668g-rf8f", datetime.date(2027, 1, 1), package="other")
    wrong_id = _entry("GHSA-zzzz-zzzz-zzzz", datetime.date(2027, 1, 1))
    blocking, _, unused = audit.apply_allowlist(findings, [other, wrong_id], TODAY)
    assert len(blocking) == 1 and unused == [other, wrong_id]


def test_allowlist_entry_missing_a_reason_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "allow.yaml"
    path.write_text(
        "entries:\n  - advisory: GHSA-x\n    ecosystem: npm\n    package: p\n    expires: 2027-01-01\n"
    )
    with pytest.raises(ValueError, match="reason"):
        audit.load_allowlist(path)


def test_shipped_allowlist_parses() -> None:
    assert isinstance(audit.load_allowlist(audit.ALLOWLIST), list)


@pytest.mark.parametrize("rel", audit.NPM_DIRS)
def test_every_audited_npm_directory_has_a_lockfile(rel: str) -> None:
    assert (ROOT / rel / "package-lock.json").is_file()


@pytest.mark.parametrize("rel", audit.PIP_FILES)
def test_every_audited_requirements_file_exists(rel: str) -> None:
    assert (ROOT / rel).is_file()


@pytest.mark.parametrize("rel", audit.CARGO_DIRS)
def test_every_audited_rust_workspace_has_a_manifest_and_a_deny_config(rel: str) -> None:
    assert (ROOT / rel / "Cargo.toml").is_file()
    assert audit._nearest_deny_toml(ROOT / rel).is_file()
