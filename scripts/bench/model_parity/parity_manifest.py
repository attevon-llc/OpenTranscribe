"""Validation of docs/results/benchmark-corpus/model_parity_sets.json (the sets and the model verdicts).

``validate`` returns a list of problems (empty when the manifest is sound); the unit test and
``build_sets.py --check`` both call it, so a rule lives once. Standard library only.
"""

from __future__ import annotations

import re
from typing import Any

_SHA256 = re.compile(r'^[0-9a-f]{64}$')
_REVISION = re.compile(r'^[0-9a-f]{40}$')
TIERS = {'A', 'B', 'in-house'}
STATUSES = {'ready', 'owned-elsewhere'}
VERDICTS = {'permitted', 'not-clearly-permitted', 'as-published-by-upstream'}
HOSTING = {'hf-mirror', 'install-time-conversion', 'read-from-upstream-wheel', 'not-hosted'}
# Which hosting path each verdict allows (project decision of 2026-12-05).
_HOSTING_FOR = {
    'permitted': {'hf-mirror', 'not-hosted'},
    'not-clearly-permitted': {'install-time-conversion'},
    'as-published-by-upstream': {'read-from-upstream-wheel'},
}


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _check_set(entry: dict[str, Any]) -> list[str]:
    where = f'set {entry.get("id", "?")}'
    problems = []
    if entry.get('tier') not in TIERS:
        problems.append(f'{where}: tier {entry.get("tier")!r} not in {sorted(TIERS)}')
    if entry.get('status') not in STATUSES:
        problems.append(f'{where}: status {entry.get("status")!r}')
    problems.extend(
        f'{where}: missing {key}' for key in ('name', 'licence', 'rule') if not entry.get(key)
    )
    problems.extend(
        f'{where}: source {source.get("path")} has no sha256'
        for source in entry.get('sources', [])
        if not _SHA256.match(source.get('sha256', ''))
    )
    if entry.get('derived') and not _SHA256.match(entry['derived'].get('sha256', '')):
        problems.append(f'{where}: derived sha256 malformed')
    if entry.get('status') == 'ready' and not entry.get('sources') and not entry.get('depends_on'):
        problems.append(f'{where}: ready but lists no sources and depends on nothing')
    # Tier B content is never published: no path of such a set may point into docs/.
    if entry.get('tier') == 'B':
        problems += [
            f'{where}: tier B path under docs/: {s}'
            for s in _strings(
                {
                    k: entry.get(k)
                    for k in ('sources', 'derived', 'source_globs', 'checkout_globs', 'repo_globs')
                }
            )
            if s.lstrip('/').startswith('docs/') or '/docs/' in s
        ]
    return problems


def _check_model(entry: dict[str, Any]) -> list[str]:
    where = f'model {entry.get("id", "?")}'
    problems = []
    if entry.get('redistribution') not in VERDICTS:
        problems.append(f'{where}: redistribution {entry.get("redistribution")!r}')
    elif entry.get('hosting') not in _HOSTING_FOR[entry['redistribution']]:
        problems.append(f'{where}: hosting {entry.get("hosting")!r} contradicts the verdict')
    problems.extend(
        f'{where}: missing {key}'
        for key in ('repo', 'licence', 'licence_source', 'role', 'convert')
        if not entry.get(key)
    )
    if entry.get('redistribution') == 'permitted' and entry.get('hosting') == 'hf-mirror':
        if not entry.get('notice'):
            problems.append(f'{where}: hosted but no NOTICE text recorded')
        if not _REVISION.match(entry.get('revision', '')):
            problems.append(f'{where}: hosted but revision is not a 40-hex commit')
    return problems


def validate(doc: dict[str, Any]) -> list[str]:
    """Every problem found in the parity manifest."""
    problems = []
    if doc.get('schema') != 'ot-model-parity-sets/v1':
        problems.append(f'schema {doc.get("schema")!r}')
    for entries, checker in (
        (doc.get('sets', []), _check_set),
        (doc.get('models', []), _check_model),
    ):
        ids = [e.get('id') for e in entries]
        problems += [f'duplicate id {i}' for i in sorted({i for i in ids if ids.count(i) > 1})]
        for entry in entries:
            problems += checker(entry)
    return problems
