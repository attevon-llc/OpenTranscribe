"""`snapshot`: the before/after state `compare` diffs. Read-only: SELECTs and GETs only."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from .runner import Runner
from .stack import Stack

SPEAKERS_SQL = (
    "SELECT COALESCE(json_agg(json_build_object('uuid', s.uuid, 'display_name', s.display_name,"
    " 'profile_uuid', p.uuid, 'identity_source', s.identity_source, 'suggested_name', s.suggested_name)"
    " ORDER BY s.id), '[]') FROM speaker s LEFT JOIN speaker_profile p ON p.id = s.profile_id"
)
HAS_RUN_SQL = "SELECT to_regclass('public.voiceprint_upgrade_run') IS NOT NULL"
RUN_SQL = (
    'SELECT row_to_json(r) FROM (SELECT state, phase, legacy_kind, pause_reason, throttle_pct, totals'
    ' FROM voiceprint_upgrade_run ORDER BY id DESC LIMIT 1) r'
)
ITEMS_SQL = (
    "SELECT COALESCE(json_object_agg(status, n), '{}') FROM"
    ' (SELECT status, count(*) AS n FROM voiceprint_upgrade_item GROUP BY status) t'
)
SKIPPED_SQL = (
    "SELECT COALESCE(json_object_agg(reason, n), '{}') FROM (SELECT COALESCE(reason, 'none') AS reason,"
    " count(*) AS n FROM voiceprint_upgrade_item WHERE status LIKE 'skipped%' GROUP BY 1) t"
)
REVIEW_SQL = (
    "SELECT COALESCE(json_agg(DISTINCT s.uuid), '[]') FROM speaker_identity_review r"
    ' JOIN speaker s ON s.id = r.speaker_id'
)
OPEN_REVIEWS_SQL = 'SELECT count(*) FROM speaker_identity_review WHERE resolved_at IS NULL'
HOURS_SQL = "SELECT COALESCE(sum(duration), 0) / 3600.0 FROM media_file WHERE status = 'completed'"
PAGE = 500


def summarize_v5_docs(docs: list[dict[str, Any]]) -> dict[str, Any]:
    """Speaker uuids, duplicate count and vector dims of the speaker documents in v5."""
    uuids = [d['speaker_uuid'] for d in docs if d.get('speaker_uuid')]
    counts = Counter(uuids)
    dims = sorted(
        {len(d['embedding']) for d in docs if d.get('speaker_uuid') and d.get('embedding')}
    )
    return {
        'speaker_uuids': sorted(counts),
        'duplicate_count': sum(n - 1 for n in counts.values() if n > 1),
        'dims': dims,
    }


def take(rn: Runner, stack: Stack) -> dict[str, Any]:
    """Capture the stack's speaker, run and review state as a snapshot document."""
    snap: dict[str, Any] = {'stack': stack.project}
    snap['speakers'] = stack.psql_json(rn, SPEAKERS_SQL) or []
    snap['library_hours'] = float(stack.psql(rn, HOURS_SQL) or 0)
    has_run = stack.psql(rn, HAS_RUN_SQL) == 't'
    snap['run'] = stack.psql_json(rn, RUN_SQL) if has_run else None
    snap['item_status_counts'] = (stack.psql_json(rn, ITEMS_SQL) or {}) if has_run else {}
    snap['skipped_by_reason'] = (stack.psql_json(rn, SKIPPED_SQL) or {}) if has_run else {}
    snap['review_speaker_uuids'] = (stack.psql_json(rn, REVIEW_SQL) or []) if has_run else []
    snap['review_count'] = int(stack.psql(rn, OPEN_REVIEWS_SQL) or 0) if has_run else 0
    rows = stack.opensearch(rn, '_cat/indices/speakers*?format=json&h=index')
    snap['indices'] = sorted(r['index'] for r in rows) if isinstance(rows, list) else []
    alias = stack.opensearch(rn, '_alias/speakers')
    snap['alias_targets'] = sorted(alias) if isinstance(alias, dict) else []
    snap['v5'] = (
        summarize_v5_docs(
            [h['_source'] for h in stack.scroll(rn, 'speakers_v5', ['speaker_uuid', 'embedding'])]
        )
        if 'speakers_v5' in snap['indices'] or rn.dry_run
        else {'speaker_uuids': [], 'duplicate_count': 0, 'dims': []}
    )
    return snap


def add_arguments(p: Any) -> None:
    """Add the snapshot subcommand arguments to ``p``."""
    p.add_argument('--out', type=Path, required=True, help='directory to write snapshot.json into')
    p.add_argument(
        '--csv-counts',
        action='store_true',
        help='also stream /export.csv?kind=skipped|review and record the row counts (GE-5)',
    )
    p.add_argument(
        '--erased',
        action='append',
        default=[],
        metavar='SPEAKER_UUID',
        help='speaker uuid whose voiceprint was GDPR-erased during the run (GE-9); repeatable',
    )
    p.add_argument(
        '--purge-residual', type=int, help='residual count reported by the purge record (GE-9)'
    )
    p.add_argument(
        '--write-guard-rejects',
        type=int,
        default=0,
        help='count of v5 write-guard rejections found in the backend logs (GE-10)',
    )


def run(rn: Runner, stack: Stack, args: Any) -> int:
    """Take a snapshot and write it to ``--out``."""
    snap = take(rn, stack)
    if args.csv_counts:
        snap['csv_row_counts'] = {
            kind: max(
                0,
                len(
                    str(
                        stack.api(
                            rn, 'GET', f'/api/admin/voiceprint-upgrade/export.csv?kind={kind}'
                        )
                        or ''
                    ).splitlines()
                )
                - 1,
            )
            for kind in ('skipped', 'review')
        }
    if args.erased:
        snap['erased_speaker_uuids'] = list(args.erased)
    if args.purge_residual is not None:
        snap['purge_residual'] = args.purge_residual
    snap['v5_write_guard_rejects'] = args.write_guard_rejects
    if rn.dry_run:
        rn.note(f'would write {args.out / "snapshot.json"}')
        return 0
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / 'snapshot.json').write_text(json.dumps(snap, indent=2, sort_keys=True) + '\n')
    print(f'wrote {args.out / "snapshot.json"}')
    return 0
