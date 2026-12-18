#!/usr/bin/env python3
"""Ratchet guard: yamllint findings in the tracked YAML may not grow.

The tracked YAML (Compose overlays, CI workflows, pre-commit config, Helm-style data) had no linter.
``yamllint`` runs here with ``config/yamllint.yaml`` (the ``default`` preset minus the three rules
Prettier owns: line length, indentation, comment indentation). Findings are counted per
``path::rule`` and compared with ``baselines/yaml_lint.txt``; the counts may only shrink. A missing
``yamllint``, a version other than the pin, or output that is not a finding exits 2: never a
silent pass.

Usage::

    check_yaml_lint.py [--root DIR] [--baseline FILE]
    check_yaml_lint.py --tighten
    check_yaml_lint.py --write-baseline --reason TEXT [--force]
    check_yaml_lint.py --empty
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _baseline as bl

_HERE = Path(__file__).resolve()
TOOL = 'yamllint'
#: The release backend/requirements-dev.txt pins; the guard refuses any other so a newer rule set
#: cannot move counts.
PINNED = '1.38.0'
CONFIG = 'scripts/guards/config/yamllint.yaml'
# parsable format: path:line:col: [level] message (rule)
_FINDING = re.compile(r'^(?P<path>.+?):\d+:\d+: \[(?:error|warning)\] .*\((?P<rule>[a-z-]+)\)$')
_SYNTAX = re.compile(r'^(?P<path>.+?):\d+:\d+: \[error\] syntax error: ')
_VERSION = re.compile(r'yamllint (?P<v>\d+\.\d+\.\d+)')
_HELM_TEMPLATE = re.compile(r'^deploy/helm/[^/]+/templates/')


def tool_version(tool: str) -> str:
    """Return the version ``yamllint --version`` reports, or ''."""
    proc = subprocess.run(  # fixed argv
        [tool, '--version'], capture_output=True, text=True, check=False
    )
    match = _VERSION.search(proc.stdout + proc.stderr)
    return match['v'] if match else ''


def parse(output: str) -> dict[str, int]:
    """Count ``path::rule`` findings in yamllint's parsable output (a syntax error is a rule)."""
    counts: Counter[str] = Counter()
    for line in output.splitlines():
        syntax = _SYNTAX.match(line)
        if syntax:
            counts[f'{syntax["path"]}::syntax-error'] += 1
            continue
        match = _FINDING.match(line)
        if match:
            counts[f'{match["path"]}::{match["rule"]}'] += 1
    return dict(counts)


def scan(root: Path, tool: str = TOOL) -> dict[str, int]:
    """Lint every tracked YAML file and return the keyed finding counts."""
    if shutil.which(tool) is None:
        msg = f'{tool} is not on PATH (pip install yamllint=={PINNED}, or run the guard-yaml-lint hook)'
        raise bl.ScanError(msg)
    found = tool_version(tool)
    if found != PINNED:
        msg = f'{tool} {PINNED} required, got {found!r}'
        raise bl.ScanError(msg)
    tracked = subprocess.run(  # fixed argv
        ['git', 'ls-files', '-z', '*.yml', '*.yaml'],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split('\0')
    # Helm chart templates are Go templates that render to YAML, not YAML: yamllint reads
    # `{{ ... }}` as a syntax error. The chart is linted by `helm lint --strict` (hook helm-lint).
    files = [f for f in tracked if f and (root / f).is_file() and not _HELM_TEMPLATE.match(f)]
    if not files:
        msg = f'no tracked YAML under {root}'
        raise bl.ScanError(msg)
    proc = subprocess.run(  # fixed argv
        [tool, '-f', 'parsable', '-c', str(root / CONFIG), *files],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode not in (0, 1, 2):
        msg = f'{tool} failed (exit {proc.returncode}): {proc.stderr.strip()[-400:]}'
        raise bl.ScanError(msg)
    findings = parse(proc.stdout)
    if proc.returncode != 0 and not findings:
        msg = f'{tool} reported failure but no finding was readable: {proc.stderr.strip()[-400:]}'
        raise bl.ScanError(msg)
    return findings


def main(argv: list[str] | None = None) -> int:
    """Run the guard and return its exit code (0 clean, 1 findings, 2 unusable input)."""
    return bl.run_scan_guard(
        argv,
        doc=__doc__ or '',
        here=_HERE,
        marker=CONFIG,
        baseline_name='yaml_lint.txt',
        scan=scan,
        unit='yamllint finding(s)',
        heading='yamllint findings beyond the baseline (fix the YAML, do not baseline):',
        ok_message=lambda f: f'yaml: {sum(f.values())} findings, all in the baseline',
        catch=(subprocess.CalledProcessError,),
    )


if __name__ == '__main__':
    sys.exit(main())
