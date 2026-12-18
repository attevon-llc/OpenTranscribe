"""Privacy-relevant settings that another screen already edits (issue #1132, plan D10).

``GET /api/admin/privacy-policy`` shows them so the privacy screen states every retention and
rights control in one place, but each keeps its one editor: file and trash retention (Data &
Storage), chat retention (Chat settings), self-service erasure (``/admin/self-erasure``), the
content-access log (``/admin/audit/content-access``), legal-acceptance retention (no editor: the
coded default, read through the database function that applies it) and ``AUDIT_LOG_RETENTION_DAYS``
(environment only). Every value is read through its owner's own reader, so this module holds no
second copy of a default or a clamp.

A preset writes only the two keys marked ``preset_writable`` (the access log and the self-service
erasure switch), with the same ``set_setting`` call their own routes use; presets never switch on
deletion of recordings or chats (plan D9).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import text

from app.core.capabilities import capability_enabled
from app.core.config import settings
from app.core.constants.accounts import LEGAL_ACCEPTANCE_RETENTION_DAYS_KEY
from app.core.constants.audit import AUDIT_CONTENT_ACCESS_DEFAULT
from app.core.constants.audit import AUDIT_CONTENT_ACCESS_SETTING_KEY
from app.core.constants.privacy import GDPR_ORG_ERASURE_DELAY_HOURS_KEY
from app.core.constants.privacy import GDPR_ORG_MEMBER_ERASURE_DELAY_HOURS_KEY
from app.core.constants.privacy import GDPR_REMOVED_MEMBER_GRACE_DAYS_KEY
from app.core.constants.privacy import GDPR_SELF_ERASURE_ENABLED_KEY
from app.core.constants.privacy import GDPR_SELF_ERASURE_GRACE_DAYS_KEY
from app.core.constants.trash import TRASH_RETENTION_DAYS_KEY
from app.services.audit.content_audit import CONTENT_ACCESS_CAPABILITY
from app.services.organizations import removed_member_service
from app.services.privacy import scheduled_erasure_service
from app.services.privacy import self_erasure_service
from app.services.system.system_settings_service import get_retention_config
from app.services.system.system_settings_service import get_setting_bool
from app.services.system.system_settings_service import set_setting

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.core.request_scope import RequestScope

#: The settings sections that edit these keys (the SPA's section ids).
SECTION_AUDIT = "audit-logs"
SECTION_ERASURE = "content-redaction"
SECTION_DATA = "data-management"
SECTION_CHAT = "chat"
SECTION_LEGAL = "legal"


@dataclass(frozen=True)
class LinkedSetting:
    """A setting shown read-only on the privacy screen.

    Attributes:
        key: ``SystemSettings`` key, or the environment variable's name.
        field: Wire name in ``LinkedPrivacySettingsOut``.
        section_id: The settings section that edits it; None when nothing in the app does.
        preset_writable: A preset may write it (through ``set_setting``, as its route does).
        capability: The deployment capability without which the value has no effect.
    """

    key: str
    field: str
    section_id: str | None
    preset_writable: bool = False
    capability: str | None = None


LINKED_SETTINGS: tuple[LinkedSetting, ...] = (
    LinkedSetting(
        AUDIT_CONTENT_ACCESS_SETTING_KEY,
        "access_log_enabled",
        SECTION_AUDIT,
        preset_writable=True,
        capability=CONTENT_ACCESS_CAPABILITY,
    ),
    LinkedSetting(GDPR_SELF_ERASURE_ENABLED_KEY, "self_erasure_enabled", SECTION_ERASURE, True),
    LinkedSetting(GDPR_SELF_ERASURE_GRACE_DAYS_KEY, "self_erasure_grace_days", SECTION_ERASURE),
    LinkedSetting(GDPR_ORG_ERASURE_DELAY_HOURS_KEY, "org_erasure_delay_hours", SECTION_ERASURE),
    LinkedSetting(
        GDPR_ORG_MEMBER_ERASURE_DELAY_HOURS_KEY, "org_member_erasure_delay_hours", SECTION_ERASURE
    ),
    LinkedSetting(GDPR_REMOVED_MEMBER_GRACE_DAYS_KEY, "removed_member_grace_days", SECTION_ERASURE),
    LinkedSetting("files.retention_enabled", "files_retention_enabled", SECTION_DATA),
    LinkedSetting("files.retention_days", "files_retention_days", SECTION_DATA),
    LinkedSetting(TRASH_RETENTION_DAYS_KEY, "trash_retention_days", SECTION_DATA),
    LinkedSetting("chat.retention_days", "chat_retention_days", SECTION_CHAT),
    LinkedSetting(
        LEGAL_ACCEPTANCE_RETENTION_DAYS_KEY, "legal_acceptance_retention_days", SECTION_LEGAL
    ),
    LinkedSetting("AUDIT_LOG_RETENTION_DAYS", "audit_log_retention_days", None),
)

LINKED_BY_KEY: dict[str, LinkedSetting] = {s.key: s for s in LINKED_SETTINGS}


def _legal_acceptance_retention_days(db: Session) -> int:
    # The database function v451 created is the one place the default and the floor apply.
    return int(db.execute(text("SELECT legal_acceptance_retention_days()")).scalar_one())


def _chat_retention_days(db: Session) -> int:
    from app.services.chat.settings import get_chat_settings

    return int(get_chat_settings(db).retention_days)


def read_linked_settings(db: Session) -> dict[str, bool | int]:
    """Each linked setting's value by wire field, read through its owner."""
    retention = get_retention_config(db)
    readers: dict[str, Callable[[], bool | int]] = {
        "access_log_enabled": lambda: get_setting_bool(
            db, AUDIT_CONTENT_ACCESS_SETTING_KEY, AUDIT_CONTENT_ACCESS_DEFAULT
        ),
        "self_erasure_enabled": lambda: self_erasure_service.is_enabled(db),
        "self_erasure_grace_days": lambda: self_erasure_service.grace_days(db),
        "org_erasure_delay_hours": lambda: _hours(db, "organization"),
        "org_member_erasure_delay_hours": lambda: _hours(db, "org_member"),
        "removed_member_grace_days": lambda: removed_member_service.grace_days(db),
        "files_retention_enabled": lambda: bool(retention["retention_enabled"]),
        "files_retention_days": lambda: int(retention["retention_days"]),
        "trash_retention_days": lambda: int(retention["trash_retention_days"]),
        "chat_retention_days": lambda: _chat_retention_days(db),
        "legal_acceptance_retention_days": lambda: _legal_acceptance_retention_days(db),
        "audit_log_retention_days": lambda: int(settings.AUDIT_LOG_RETENTION_DAYS),
    }
    return {s.field: readers[s.field]() for s in LINKED_SETTINGS}


def _hours(db: Session, subject_type: str) -> int:
    return int(scheduled_erasure_service.delay_for(db, subject_type).total_seconds() // 3600)


def unavailable_reason(setting: LinkedSetting, request: RequestScope | None) -> str | None:
    """Why a preset cannot write ``setting`` on this deployment, or None when it can."""
    if not setting.preset_writable:
        return "not_preset_writable"
    if setting.capability and not capability_enabled(setting.capability, request):
        return "capability_unavailable"
    return None


def write_linked_setting(db: Session, key: str, value: bool) -> None:
    """Write a preset-writable linked key the way its own route does (``set_setting``)."""
    setting = LINKED_BY_KEY[key]
    if not setting.preset_writable:
        raise ValueError(f"{key} is not written by a preset")
    set_setting(db, key, value)
