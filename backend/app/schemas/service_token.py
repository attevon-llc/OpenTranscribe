"""Wire contract of ``/api/admin/service-accounts`` (issue #1393, design section 13).

Public UUIDs only; no integer key, digest or secret is ever on the wire except the one-time
``token`` of ``ServiceTokenCreatedResponse``. The server computes ``expires_at`` from
``expires_in_days`` so client clocks and time zones cannot matter. The bounds mirror the
``service_token`` CHECK constraints (v473).
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from pydantic import Field
from pydantic import field_validator

from app.core.constants.accounts import SERVICE_TOKEN_DEFAULT_MAX_CONCURRENT_JOBS
from app.core.constants.accounts import SERVICE_TOKEN_DEFAULT_RATE_PER_MINUTE
from app.core.constants.accounts import SERVICE_TOKEN_DEFAULT_TTL_DAYS
from app.core.constants.accounts import SERVICE_TOKEN_MAX_CONCURRENT_JOBS
from app.core.constants.accounts import SERVICE_TOKEN_MAX_RATE_PER_MINUTE
from app.core.constants.accounts import SERVICE_TOKEN_MAX_TTL_DAYS
from app.core.constants.accounts import SERVICE_TOKEN_ROTATION_DEFAULT_GRACE_HOURS
from app.core.constants.accounts import SERVICE_TOKEN_ROTATION_MAX_GRACE_HOURS
from app.core.service_scopes import ServiceTokenStatus

ServiceTokenScope = Literal["media:submit", "media:read", "media:delete"]


class ServiceAccountCreate(BaseModel):
    """Create a non-person integration account."""

    name: str = Field(..., min_length=1, max_length=255)

    @field_validator("name")
    @classmethod
    def _strip(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped


class ServiceAccountResponse(BaseModel):
    """A service account as listed."""

    uuid: UUID
    name: str
    is_active: bool
    created_at: datetime | None = None
    active_token_count: int = 0
    last_used_at: datetime | None = None


class ServiceAccountPage(BaseModel):
    """A keyset page of service accounts (``uuid DESC``); ``next_cursor`` null on the last."""

    items: list[ServiceAccountResponse]
    next_cursor: UUID | None = None


class ServiceTokenCreate(BaseModel):
    """Issue a token to a service account."""

    name: str = Field(..., min_length=1, max_length=255)
    scopes: list[ServiceTokenScope] = Field(..., min_length=1)
    expires_in_days: int = Field(
        SERVICE_TOKEN_DEFAULT_TTL_DAYS, ge=1, le=SERVICE_TOKEN_MAX_TTL_DAYS
    )
    rate_limit_per_minute: int = Field(
        SERVICE_TOKEN_DEFAULT_RATE_PER_MINUTE, ge=1, le=SERVICE_TOKEN_MAX_RATE_PER_MINUTE
    )
    max_concurrent_jobs: int = Field(
        SERVICE_TOKEN_DEFAULT_MAX_CONCURRENT_JOBS, ge=1, le=SERVICE_TOKEN_MAX_CONCURRENT_JOBS
    )

    @field_validator("scopes")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("scopes must be unique")
        return value


class ServiceTokenRotate(BaseModel):
    """Replace a token; the old one stops at once (grace 0) or after the grace period."""

    grace_period_hours: int = Field(
        SERVICE_TOKEN_ROTATION_DEFAULT_GRACE_HOURS, ge=0, le=SERVICE_TOKEN_ROTATION_MAX_GRACE_HOURS
    )
    expires_in_days: int = Field(
        SERVICE_TOKEN_DEFAULT_TTL_DAYS, ge=1, le=SERVICE_TOKEN_MAX_TTL_DAYS
    )


class ServiceTokenResponse(BaseModel):
    """A token as listed. Never carries the secret or its digest."""

    uuid: UUID
    name: str
    scopes: list[str]
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    rate_limit_per_minute: int
    max_concurrent_jobs: int
    display_status: ServiceTokenStatus
    replaced_by_uuid: UUID | None = None


class ServiceTokenCreatedResponse(ServiceTokenResponse):
    """The create/rotate answer: the ONLY place the plaintext token ever appears."""

    token: str


class ServiceTokenPage(BaseModel):
    """A keyset page of one account's tokens (``uuid DESC``)."""

    items: list[ServiceTokenResponse]
    next_cursor: UUID | None = None
