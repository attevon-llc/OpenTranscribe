"""Index on ``user`` that the runner builds concurrently after the upgrade (v473, #1393)."""

from __future__ import annotations

from app.db.concurrent_indexes import IndexSpec

#: The keyset page of ``GET /admin/service-accounts`` (``auth_type = 'service'``, ``uuid DESC``).
#: Partial, so it holds only the service accounts.
SERVICE_ACCOUNT_UUID = IndexSpec(
    "ix_user_service_account_uuid",
    "user",
    ("uuid DESC",),
    where="auth_type = 'service'",
)

SERVICE_ACCOUNT_INDEXES = (SERVICE_ACCOUNT_UUID,)
