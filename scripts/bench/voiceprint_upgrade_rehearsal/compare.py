"""Gate GE assertions over two rehearsal snapshots (Wave E plan section 14).

A snapshot is the JSON `snapshot` writes (see snapshot.py). `compare()` is pure: it returns
`Failure`s and touches nothing. Every check names the GE row it enforces.

Snapshot keys used here: speakers[{uuid, display_name, profile_uuid, identity_source}],
review_speaker_uuids, review_count, run{state, legacy_kind}|null, item_status_counts,
skipped_by_reason, csv_row_counts{skipped, review} (optional), indices, alias_targets,
v5{speaker_uuids, duplicate_count, dims}, v5_write_guard_rejects, erased_speaker_uuids,
purge_residual.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

SCENARIOS = ('empty-install', 'upgrade', 'upgrade-v3')
V5 = 'speakers_v5'
MACHINE_SOURCES = frozenset({'voiceprint', 'voiceprint_link'})
EMBEDDING_DIM = 256


@dataclass(frozen=True)
class Failure:
    """One failed comparison check with its code and message."""

    code: str
    message: str


def _is_human(sp: dict[str, Any]) -> bool:
    # NULL identity_source reads as human when a profile is linked (Wave E plan 1.2)
    src = sp.get('identity_source')
    return src == 'human' or (src is None and sp.get('profile_uuid') is not None)


def _identity(sp: dict[str, Any]) -> tuple[Any, Any]:
    return sp.get('display_name'), sp.get('profile_uuid')


def _check_identities(before: dict[str, Any], after: dict[str, Any]) -> list[Failure]:
    out: list[Failure] = []
    after_by_uuid = {s['uuid']: s for s in after.get('speakers', [])}
    reviewed = set(after.get('review_speaker_uuids', []))
    for sp in before.get('speakers', []):
        now = after_by_uuid.get(sp['uuid'])
        if _is_human(sp) and _identity(sp) != (None, None):
            if now is None or _identity(now) != _identity(sp):
                out.append(Failure('GE-2', f'human identity changed or lost: speaker {sp["uuid"]}'))
        elif (
            sp.get('identity_source') in MACHINE_SOURCES
            and now is not None
            and _identity(now) != _identity(sp)
            and sp['uuid'] not in reviewed
        ):
            out.append(
                Failure('GE-3', f'machine identity changed with no review row: {sp["uuid"]}')
            )
    return out


def _check_indices(after: dict[str, Any]) -> list[Failure]:
    out: list[Failure] = []
    extra = [i for i in after.get('indices', []) if i != V5]
    if extra or V5 not in after.get('indices', []):
        out.append(
            Failure('GE-12', f'speakers* indices must be only {V5}, got {after.get("indices")}')
        )
    if after.get('alias_targets') != [V5]:
        out.append(
            Failure('GE-12', f'alias must point only at {V5}, got {after.get("alias_targets")}')
        )
    return out


def _check_v5(after: dict[str, Any]) -> list[Failure]:
    out: list[Failure] = []
    v5 = after.get('v5', {})
    if v5.get('duplicate_count', 0):
        out.append(Failure('GE-6', f'{v5["duplicate_count"]} duplicate v5 documents'))
    bad_dims = [d for d in v5.get('dims', []) if d != EMBEDDING_DIM]
    if bad_dims:
        out.append(Failure('GE-10', f'non-{EMBEDDING_DIM}-d vectors in v5: {bad_dims}'))
    if after.get('v5_write_guard_rejects', 0):
        out.append(
            Failure('GE-10', f'write guard rejected {after["v5_write_guard_rejects"]} writes')
        )
    erased = set(after.get('erased_speaker_uuids', [])) & set(v5.get('speaker_uuids', []))
    if erased:
        out.append(Failure('GE-9', f'erased voiceprints resurrected in v5: {sorted(erased)}'))
    if after.get('purge_residual', 0):
        out.append(Failure('GE-9', f'purge residual is {after["purge_residual"]}, expected 0'))
    return out


def _check_counts(after: dict[str, Any]) -> list[Failure]:
    out: list[Failure] = []
    pending = after.get('item_status_counts', {}).get('pending', 0)
    if pending:
        out.append(Failure('GE-6', f'{pending} items still pending after the run'))
    csv_counts = after.get('csv_row_counts')
    if csv_counts is not None:
        skipped = sum(after.get('skipped_by_reason', {}).values())
        if csv_counts.get('skipped') != skipped:
            out.append(
                Failure('GE-5', f'skipped CSV rows {csv_counts.get("skipped")} != DB {skipped}')
            )
        if csv_counts.get('review') != after.get('review_count'):
            out.append(
                Failure(
                    'GE-5',
                    f'review CSV rows {csv_counts.get("review")} != DB {after.get("review_count")}',
                )
            )
    return out


def _check_reference(after: dict[str, Any], ref: dict[str, Any]) -> list[Failure]:
    out: list[Failure] = []
    if after.get('item_status_counts') != ref.get('item_status_counts'):
        out.append(
            Failure('GE-6', 'item status counts differ from the uninterrupted reference run')
        )
    if set(after.get('v5', {}).get('speaker_uuids', [])) != set(
        ref.get('v5', {}).get('speaker_uuids', [])
    ):
        out.append(Failure('GE-6', 'v5 speaker set differs from the uninterrupted reference run'))
    return out


def compare(
    before: dict[str, Any] | None,
    after: dict[str, Any],
    *,
    scenario: str,
    reference: dict[str, Any] | None = None,
) -> list[Failure]:
    """Return every gate failure; an empty list means GE passes for this run."""
    if scenario not in SCENARIOS:
        raise ValueError(f'unknown scenario {scenario!r}')
    if scenario == 'empty-install':
        out = (
            []
            if after.get('run') is None
            else [Failure('GE-1', 'a fresh install created an upgrade run')]
        )
        return out + _check_indices(after)
    if before is None:
        raise ValueError('--before is required for an upgrade scenario')
    out = _check_identities(before, after)
    run = after.get('run') or {}
    if run.get('state') != 'complete':
        out.append(Failure('GE-RUN', f"run state is {run.get('state')!r}, expected 'complete'"))
    out += _check_indices(after) + _check_v5(after) + _check_counts(after)
    if reference is not None:
        out += _check_reference(after, reference)
    return out


def _load(path: Path) -> dict[str, Any]:
    data = json.loads((path / 'snapshot.json').read_text() if path.is_dir() else path.read_text())
    if not isinstance(data, dict):
        raise SystemExit(f'{path}: snapshot is not a JSON object')
    return data


def add_arguments(p: argparse.ArgumentParser) -> None:
    """Add the ``compare`` subcommand arguments to ``p``."""
    p.add_argument(
        '--before',
        type=Path,
        help='snapshot dir/file taken on the old version (not for empty-install)',
    )
    p.add_argument(
        '--after', type=Path, required=True, help='snapshot dir/file taken after the run'
    )
    p.add_argument('--scenario', choices=SCENARIOS, default='upgrade')
    p.add_argument(
        '--reference', type=Path, help='snapshot of an uninterrupted run, for GE-6 (R4 vs R2)'
    )
    p.add_argument('--report', type=Path, help='write ge-report.json here')


def run(args: argparse.Namespace) -> int:
    """Compare the snapshots, write the report and return a non-zero code on failure."""
    failures = compare(
        _load(args.before) if args.before else None,
        _load(args.after),
        scenario=args.scenario,
        reference=_load(args.reference) if args.reference else None,
    )
    report = {
        'scenario': args.scenario,
        'passed': not failures,
        'failures': [asdict(f) for f in failures],
    }
    if args.report:
        args.report.write_text(json.dumps(report, indent=2) + '\n')
    for f in failures:
        print(f'FAIL {f.code}: {f.message}', file=sys.stderr)
    print(f'GE {args.scenario}: {"PASS" if not failures else f"{len(failures)} failure(s)"}')
    return 1 if failures else 0
