"""The one statement behind a page of the stuck-file listing (``GET /files/management/stuck``)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ColumnElement
from sqlalchemy import and_
from sqlalchemy import func
from sqlalchemy import not_
from sqlalchemy import or_
from sqlalchemy.orm import Session
from sqlalchemy.orm import load_only

from app.core.enums import FileStatus
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.models.media import MediaFile
from app.services.access.platform_bypass import PlatformBypass
from app.services.files.file_availability import available_pred
from app.services.jobs.file_job_queries import stuck_file_criteria
from app.utils.db_helpers import owned_in_tenant


def readable_by(
    bypass: PlatformBypass, user_id: int, organization_id: OrgScope = UNSCOPED
) -> ColumnElement[bool]:
    """The files a caller may read, as a WHERE term (the per-file rule of the read surfaces).

    A trashed file is nobody's. The platform role reaches a file by its tenant
    (``PlatformBypass.reach_criterion``) and then also sees it while quarantined; anyone else sees
    only their own file inside the active tenant, and not while it is quarantined.
    """
    own = owned_in_tenant(MediaFile, user_id=user_id, organization_id=organization_id)
    reached = bypass.reach_criterion(MediaFile.organization_id, MediaFile.user_id)
    return or_(
        and_(reached, available_pred(include_quarantined=True)),
        and_(own, available_pred()),
    )


def stuck_candidate_page(
    db: Session,
    *,
    threshold_time: datetime,
    legal_refusal_category: str,
    readable: ColumnElement[bool],
    retry_ceiling: int | None,
    after_id: int,
    limit: int,
) -> list[MediaFile]:
    """Up to ``limit`` files that may be stuck and are readable, by key, after ``after_id``.

    Keyset paged on the primary key, so a later page starts at its cursor instead of reading the
    pages before it. An ERROR file whose retries are spent is left out here (``retry_ceiling`` is
    the limit, None for none), as the recovery scan leaves it out.
    """
    query = (
        db.query(MediaFile)
        .options(
            load_only(
                MediaFile.id,
                MediaFile.uuid,
                MediaFile.filename,
                MediaFile.status,
                MediaFile.active_task_id,
                MediaFile.task_started_at,
                MediaFile.task_last_update,
                MediaFile.recovery_attempts,
                MediaFile.user_id,
                MediaFile.organization_id,
            ),
        )
        .filter(
            *stuck_file_criteria(threshold_time, legal_refusal_category),
            readable,
            MediaFile.id > after_id,
        )
    )
    if retry_ceiling is not None:
        query = query.filter(
            not_(
                and_(
                    MediaFile.status == FileStatus.ERROR,
                    func.coalesce(MediaFile.retry_count, 0) >= retry_ceiling,
                )
            )
        )
    return query.order_by(MediaFile.id).limit(limit).all()
