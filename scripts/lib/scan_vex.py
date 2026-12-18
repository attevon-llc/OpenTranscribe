#!/usr/bin/env python3
"""Reject an OpenVEX document that accepts a finding without saying why (DEP-6).

An accepted finding is a statement, and a statement with no stated reason is a silent allowlist
entry. OpenVEX spec (https://github.com/openvex/spec/blob/main/OPENVEX-SPEC.md): a ``not_affected``
statement must carry one of the five ``justification`` labels (or an ``impact_statement``); we
require BOTH, the label so a tool can read it and the text so a human can check it. ``fixed``
must cite its evidence in ``status_notes``; ``affected`` needs an ``action_statement``;
``under_investigation`` accepts nothing, so it is refused here.

    scan_vex.py FILE...        exit 0 all valid, 1 a statement is rejected, 2 unreadable input
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

JUSTIFICATIONS = frozenset(
    {
        'component_not_present',
        'vulnerable_code_not_present',
        'vulnerable_code_not_in_execute_path',
        'vulnerable_code_cannot_be_controlled_by_adversary',
        'inline_mitigations_already_exist',
    }
)
STATUSES = frozenset({'not_affected', 'fixed', 'affected'})


def _statement_errors(st: object) -> list[str]:
    if not isinstance(st, dict):
        return ['statement is not an object']
    vuln = st.get('vulnerability')
    name = vuln.get('name') if isinstance(vuln, dict) else None
    label = f'{name or "<no vulnerability name>"}'
    errors: list[str] = []
    if not name:
        errors.append(f'{label}: no vulnerability name')
    if not st.get('products'):
        errors.append(f'{label}: no products')
    status = st.get('status')
    if status not in STATUSES:
        errors.append(f'{label}: status {status!r} accepts nothing (one of {sorted(STATUSES)})')
    elif status == 'not_affected':
        if st.get('justification') not in JUSTIFICATIONS:
            errors.append(
                f'{label}: not_affected needs a justification label from {sorted(JUSTIFICATIONS)}, '
                f'got {st.get("justification")!r}'
            )
        if not str(st.get('impact_statement', '')).strip():
            errors.append(f'{label}: not_affected needs a written impact_statement')
    elif status == 'fixed':
        if not re.search(r'https://\S+', str(st.get('status_notes', ''))):
            errors.append(f'{label}: fixed cites no evidence URL in status_notes')
    elif not str(st.get('action_statement', '')).strip():
        errors.append(f'{label}: affected needs an action_statement')
    return errors


def document_errors(path: Path) -> list[str]:
    """Every reason ``path`` is not an acceptable OpenVEX document; raises OSError/ValueError if unreadable."""
    doc = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(doc, dict) or not str(doc.get('@context', '')).startswith(
        'https://openvex.dev/ns/'
    ):
        return [f'{path}: not an OpenVEX document (@context)']
    statements = doc.get('statements')
    if not isinstance(statements, list) or not statements:
        return [f'{path}: no statements']
    return [f'{path}: {e}' for st in statements for e in _statement_errors(st)]


def main(argv: list[str]) -> int:
    """Check every FILE; the exit status is the verdict (module docstring)."""
    if not argv:
        print('usage: scan_vex.py FILE...', file=sys.stderr)
        return 2
    failed = False
    for arg in argv:
        try:
            errors = document_errors(Path(arg))
        except (OSError, ValueError) as exc:
            print(f'{arg}: unreadable: {exc}', file=sys.stderr)
            return 2
        for error in errors:
            print(error, file=sys.stderr)
        failed = failed or bool(errors)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
