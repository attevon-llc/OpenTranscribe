#!/usr/bin/env python3
"""Dependency audit gate: refuses a tree that carries a known critical/high advisory.

One tool for every place that asks "is this tree safe to ship": the PR workflow, the weekly
security scan and the release ``verify`` stage. It audits the LOCKED versions in the working
tree, so it answers for the tree being released, not for the default branch GitHub's Dependabot
alerts are raised against.

Audits (all read lockfiles / pins; nothing is installed and no stack is needed):

* npm: ``npm audit --package-lock-only`` for ``frontend`` and ``docs-site``.
  Blocks at ``--threshold`` (default ``high``). Only advisories that name the vulnerable
  package itself count; npm's "depends on a vulnerable X" cascade entries are skipped because
  the advisory they inherit is already reported, and an allowlisted root cause must not be
  re-raised through its parents.
* pip: ``pip-audit --no-deps --disable-pip`` for each shipped ``backend/requirements*.txt``
  (requirements, -lite, -test, -dev, -eval-judge). pip-audit reports no severity, so every
  known vulnerability blocks. ``requirements-eval.txt`` carries unpinned research dependencies
  that are never installed in an image and cannot be audited by pin.
* cargo: ``cargo deny check advisories`` for every Rust workspace (engine, its fuzz and kernel
  workspaces, the spikes). cargo-deny has no severity either. Its ignores stay in each
  ``deny.toml``, where they already carry a reason, a date and a retirement condition.

Exceptions for npm and pip live in ONE file, ``security/dependency-audit-allowlist.yaml``: an
advisory id, the package, a written reason and an expiry date. An expired entry fails the run
(the exception was a loan, not a gift); an entry that matches nothing is reported so it can be
deleted.

Exit codes: 0 clean, 1 blocking advisories (or expired allowlist entries), 2 misuse,
3 an audit could not run (a missing tool or an unreadable report). Both 1 and 3 stop a release:
a tool that did not run is not a pass.

Usage::

    python3 scripts/security/dependency-audit.py                      # everything, threshold high
    python3 scripts/security/dependency-audit.py --only npm,pip       # CI jobs without a Rust toolchain
    python3 scripts/security/dependency-audit.py --json-out audit.json
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ALLOWLIST = REPO_ROOT / 'security' / 'dependency-audit-allowlist.yaml'

NPM_DIRS = ('frontend', 'docs-site')
PIP_FILES = (
    'backend/requirements.txt',
    'backend/requirements-lite.txt',
    'backend/requirements-test.txt',
    'backend/requirements-dev.txt',
    'backend/requirements-eval-judge.txt',
)
CARGO_DIRS = (
    'engine',
    'engine/fuzz',
    'engine/kernels/ot-engine-kernels',
    'engine/kernels/ot-nn-kernels',
    'engine/kernels/ot-whisper-kernels',
    'tools/engine-spikes',
    'tools/engine-spikes/whisper-native',
)
# Version pinned like the CI install (security-scan.yml); only used when no pip-audit is on PATH.
PIP_AUDIT_PIN = 'pip-audit==2.10.1'

SEVERITY_RANK = {'info': 0, 'low': 1, 'moderate': 2, 'medium': 2, 'high': 3, 'critical': 4}
CALL_TIMEOUT_S = 600


class AuditUnavailableError(Exception):
    """An audit could not run or its report could not be read (exit 3, never a pass)."""


@dataclasses.dataclass(frozen=True)
class Finding:
    """One advisory on one package in one audited target."""

    ecosystem: str
    target: str
    package: str
    advisory: str
    severity: str
    detail: str = ''


@dataclasses.dataclass(frozen=True)
class AllowEntry:
    """One reasoned, dated exception from security/dependency-audit-allowlist.yaml."""

    advisory: str
    ecosystem: str
    package: str
    reason: str
    expires: datetime.date


def parse_npm_audit(report: dict, target: str, threshold: str) -> list[Finding]:
    """Advisories at or above ``threshold`` that name their own package (not cascade entries)."""
    if 'vulnerabilities' not in report:
        raise AuditUnavailableError(
            f"npm audit for {target} returned no 'vulnerabilities' key: {report.get('error', report)}"
        )
    floor = SEVERITY_RANK[threshold]
    found: dict[tuple[str, str], Finding] = {}
    for name, vuln in report['vulnerabilities'].items():
        for via in vuln.get('via', []):
            if not isinstance(via, dict):
                continue
            severity = via.get('severity', 'info')
            if SEVERITY_RANK.get(severity, 0) < floor:
                continue
            url = via.get('url', '')
            advisory = url.rsplit('/', 1)[-1] if url else str(via.get('source', 'unknown'))
            package = via.get('name', name)
            found[(package, advisory)] = Finding(
                'npm',
                target,
                package,
                advisory,
                severity,
                f'{via.get("title", "")} ({via.get("range", "")})',
            )
    return sorted(found.values(), key=lambda f: (f.package, f.advisory))


def parse_pip_audit(report: dict, target: str) -> list[Finding]:
    """Every vulnerability pip-audit lists; it carries no severity, so all of them block."""
    if 'dependencies' not in report:
        raise AuditUnavailableError(f"pip-audit for {target} returned no 'dependencies' key")
    findings = []
    for dep in report['dependencies']:
        for vuln in dep.get('vulns', []):
            ids = [vuln['id'], *vuln.get('aliases', [])]
            advisory = next((i for i in ids if i.startswith('GHSA-')), vuln['id'])
            fixes = ', '.join(vuln.get('fix_versions', [])) or 'no fix published'
            findings.append(
                Finding(
                    'pip',
                    target,
                    dep['name'],
                    advisory,
                    'unrated',
                    f'{dep["version"]}; fixed in {fixes}; ids {", ".join(ids)}',
                )
            )
    return findings


def load_allowlist(path: Path) -> list[AllowEntry]:
    """Read and validate the allowlist; an entry without a reason or expiry is an error."""
    doc = yaml.safe_load(path.read_text()) or {}
    entries = []
    for raw in doc.get('entries') or []:
        missing = [
            k for k in ('advisory', 'ecosystem', 'package', 'reason', 'expires') if not raw.get(k)
        ]
        if missing:
            raise ValueError(f'{path}: allowlist entry {raw} lacks {", ".join(missing)}')
        expires = raw['expires']
        if not isinstance(expires, datetime.date):
            expires = datetime.date.fromisoformat(str(expires))
        entries.append(
            AllowEntry(
                raw['advisory'],
                raw['ecosystem'],
                raw['package'],
                str(raw['reason']).strip(),
                expires,
            )
        )
    return entries


def apply_allowlist(
    findings: list[Finding], entries: list[AllowEntry], today: datetime.date
) -> tuple[list[Finding], list[AllowEntry], list[AllowEntry]]:
    """Return (blocking findings, expired entries, entries that matched nothing)."""
    expired = [e for e in entries if e.expires < today]
    live = [e for e in entries if e.expires >= today]
    used: set[AllowEntry] = set()
    blocking = []
    for finding in findings:
        match = next(
            (
                e
                for e in live
                if e.ecosystem == finding.ecosystem
                and e.package == finding.package
                and e.advisory in finding.detail + ' ' + finding.advisory
            ),
            None,
        )
        if match:
            used.add(match)
        else:
            blocking.append(finding)
    unused = [e for e in entries if e not in used and e not in expired]
    return blocking, expired, unused


def _run(cmd: list[str], cwd: Path, ok_codes: tuple[int, ...]) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=CALL_TIMEOUT_S, check=False
        )
    except FileNotFoundError as exc:
        raise AuditUnavailableError(f'{cmd[0]} is not installed ({exc})') from exc
    except subprocess.TimeoutExpired as exc:
        raise AuditUnavailableError(f'{" ".join(cmd)} timed out after {CALL_TIMEOUT_S}s') from exc
    if proc.returncode not in ok_codes:
        raise AuditUnavailableError(
            f'{" ".join(cmd)} exited {proc.returncode}: {proc.stderr.strip()[-400:]}'
        )
    return proc


def audit_npm(threshold: str) -> list[Finding]:
    """Run npm audit over every lockfile and return the findings at or above ``threshold``."""
    findings: list[Finding] = []
    for rel in NPM_DIRS:
        cwd = REPO_ROOT / rel
        if not (cwd / 'package-lock.json').is_file():
            raise AuditUnavailableError(f'{rel}/package-lock.json is missing')
        # npm audit exits 1 when it finds anything; the JSON on stdout is the verdict.
        proc = _run(['npm', 'audit', '--json', '--package-lock-only'], cwd, (0, 1))
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise AuditUnavailableError(
                f'npm audit for {rel} printed no JSON: {proc.stdout[:200]!r}'
            ) from exc
        findings += parse_npm_audit(report, rel, threshold)
    return findings


def _pip_audit_cmd() -> list[str]:
    for candidate in (shutil.which('pip-audit'), str(REPO_ROOT / 'backend/venv/bin/pip-audit')):
        if candidate and Path(candidate).is_file():
            return [candidate]
    if shutil.which('uvx'):
        return ['uvx', PIP_AUDIT_PIN]
    raise AuditUnavailableError('pip-audit is not installed (pip install pip-audit, or install uv)')


def audit_pip() -> list[Finding]:
    """Run pip-audit over every shipped requirements file."""
    base = _pip_audit_cmd()
    findings: list[Finding] = []
    for rel in PIP_FILES:
        # exit 1 = vulnerabilities found, the JSON is still complete.
        proc = _run(
            [
                *base,
                '-r',
                rel,
                '--no-deps',
                '--disable-pip',
                '--progress-spinner',
                'off',
                '-f',
                'json',
            ],
            REPO_ROOT,
            (0, 1),
        )
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise AuditUnavailableError(
                f'pip-audit for {rel} printed no JSON: {proc.stdout[:200]!r}'
            ) from exc
        findings += parse_pip_audit(report, rel)
    return findings


def _nearest_deny_toml(directory: Path) -> Path:
    for parent in (directory, *directory.parents):
        if (parent / 'deny.toml').is_file():
            return parent / 'deny.toml'
    raise AuditUnavailableError(f'no deny.toml at or above {directory}')


def audit_cargo() -> list[Finding]:
    """Run cargo-deny's advisory check in every Rust workspace."""
    findings: list[Finding] = []
    for rel in CARGO_DIRS:
        cwd = REPO_ROOT / rel
        config = _nearest_deny_toml(cwd)
        proc = _run(
            [
                'cargo',
                'deny',
                '--manifest-path',
                str(cwd / 'Cargo.toml'),
                '--config',
                str(config),
                'check',
                'advisories',
            ],
            cwd,
            (0, 1),
        )
        if proc.returncode == 1:
            errors = [line for line in proc.stderr.splitlines() if line.startswith('error[')]
            findings.append(
                Finding(
                    'cargo',
                    rel,
                    'see detail',
                    'cargo-deny',
                    'unrated',
                    '; '.join(errors) or proc.stderr[-300:],
                )
            )
    return findings


AUDITS = {
    'npm': audit_npm,
    'pip': lambda _threshold: audit_pip(),
    'cargo': lambda _threshold: audit_cargo(),
}


def main(argv: list[str] | None = None) -> int:
    """Run the selected audits, apply the allowlist and return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--only', default='npm,pip,cargo', help='comma list of npm, pip, cargo')
    parser.add_argument(
        '--threshold', default='high', choices=['low', 'moderate', 'high', 'critical']
    )
    parser.add_argument('--json-out', type=Path, help='write the full result here')
    parser.add_argument('--today', help='ISO date to judge allowlist expiry by (tests)')
    args = parser.parse_args(argv)

    selected = [s.strip() for s in args.only.split(',') if s.strip()]
    if not selected or any(s not in AUDITS for s in selected):
        print(f'--only must be a comma list of {", ".join(AUDITS)}', file=sys.stderr)
        return 2
    today = (
        datetime.date.fromisoformat(args.today)
        if args.today
        else datetime.datetime.now(datetime.UTC).astimezone().date()
    )

    try:
        entries = load_allowlist(ALLOWLIST)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f'cannot read {ALLOWLIST.relative_to(REPO_ROOT)}: {exc}', file=sys.stderr)
        return 3

    findings: list[Finding] = []
    unavailable: list[str] = []
    for name in selected:
        try:
            part = AUDITS[name](args.threshold)
        except AuditUnavailableError as exc:
            unavailable.append(f'{name}: {exc}')
            continue
        print(f'  {name}: {len(part)} finding(s) at or above the threshold', file=sys.stderr)
        findings += part

    scoped = [f for f in findings if f.ecosystem != 'cargo']
    blocking, expired, unused = apply_allowlist(scoped, entries, today)
    blocking += [f for f in findings if f.ecosystem == 'cargo']

    for f in blocking:
        print(
            f'BLOCKING  {f.ecosystem:5} {f.target:38} {f.package} {f.advisory} [{f.severity}] {f.detail}',
            file=sys.stderr,
        )
    for e in expired:
        print(
            f'EXPIRED   allowlist entry {e.advisory} ({e.package}) expired {e.expires}: fix it or renew with a new reason',
            file=sys.stderr,
        )
    for e in unused:
        print(
            f'UNUSED    allowlist entry {e.advisory} ({e.package}) matches nothing: delete it',
            file=sys.stderr,
        )
    for note in unavailable:
        print(f'COULD NOT RUN  {note}', file=sys.stderr)

    if args.json_out:
        args.json_out.write_text(
            json.dumps(
                {
                    'threshold': args.threshold,
                    'blocking': [dataclasses.asdict(f) for f in blocking],
                    'expired': [e.advisory for e in expired],
                    'unused': [e.advisory for e in unused],
                    'unavailable': unavailable,
                },
                indent=2,
            )
            + '\n'
        )

    if blocking or expired:
        print(
            f'FAIL: {len(blocking)} blocking advisory(ies), {len(expired)} expired allowlist entry(ies)',
            file=sys.stderr,
        )
        return 1
    if unavailable:
        print('NOT MEASURED: an audit could not run, so this is not a pass', file=sys.stderr)
        return 3
    print('dependency audit clean', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
