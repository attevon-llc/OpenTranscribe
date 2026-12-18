"""Deletion of leftover test organizations (the one resource with no API delete route)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from cleanup_test_data.finders import Candidate
from cleanup_test_data.shapes import organization_matches_shape


def delete_organizations(engine: Any, candidates: list[Candidate], cutoff: int) -> tuple[int, bool]:
    """Delete each candidate organization in its own transaction. ``(deleted, any_failed)``.

    Reached only through the ``effective_execute`` guard in ``cli._sweep_records``
    (``test_cleanup_test_data_safety.py``'s AST scan). Runs AFTER every API delete, so the
    collections, tags and profiles that reference an organization (``ON DELETE NO ACTION``) are
    already gone; memberships, policies and holds cascade in the database. The shape and the
    liveness cutoff are checked again inside the delete itself, so a row renamed or created
    since discovery is refused. A row that is still referenced is BLOCKED, reported with the
    database's own reason, never forced.
    """
    deleted = 0
    any_failed = False
    for cand in candidates:
        try:
            with engine.begin() as conn:
                row = conn.execute(
                    text('SELECT name, external_org_id FROM organization WHERE uuid = :u'),
                    {'u': cand.uuid},
                ).one_or_none()
                if row is None:
                    deleted += 1  # already gone: the postcondition holds
                    continue
                if not organization_matches_shape(row.name, row.external_org_id):
                    any_failed = True
                    print(f'  REFUSED  organization {cand.label}: no longer a registered shape')
                    continue
                result = conn.execute(
                    text(
                        'DELETE FROM organization WHERE uuid = :u '
                        'AND created_at < to_timestamp(:cutoff)'
                    ),
                    {'u': cand.uuid, 'cutoff': cutoff},
                )
            if result.rowcount == 1:
                deleted += 1
            else:
                any_failed = True
                print(f'  REFUSED  organization {cand.label}: newer than the liveness cutoff')
        except SQLAlchemyError as exc:
            any_failed = True
            reason = str(getattr(exc, 'orig', exc)).splitlines()[0][:200]
            print(f'  BLOCKED  organization {cand.label} ({cand.uuid}): {reason}')
    return deleted, any_failed
