"""Admin request bounds for service accounts and tokens (issue #1393, design section 13)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.service_token import ServiceAccountCreate
from app.schemas.service_token import ServiceTokenCreate
from app.schemas.service_token import ServiceTokenCreatedResponse
from app.schemas.service_token import ServiceTokenResponse
from app.schemas.service_token import ServiceTokenRotate


def test_token_defaults_match_the_coded_defaults() -> None:
    body = ServiceTokenCreate(name="ingest", scopes=["media:read"])
    assert (body.expires_in_days, body.rate_limit_per_minute, body.max_concurrent_jobs) == (
        90,
        120,
        2,
    )
    rotate = ServiceTokenRotate()
    assert (rotate.grace_period_hours, rotate.expires_in_days) == (24, 90)


@pytest.mark.parametrize(
    "overrides",
    [
        {"scopes": []},
        {"scopes": ["media:read", "media:read"]},
        {"scopes": ["media:admin"]},
        {"expires_in_days": 0},
        {"expires_in_days": 366},
        {"rate_limit_per_minute": 0},
        {"rate_limit_per_minute": 6001},
        {"max_concurrent_jobs": 0},
        {"max_concurrent_jobs": 51},
        {"name": ""},
        {"name": "x" * 256},
    ],
)
def test_token_create_rejects_out_of_bounds_values(overrides) -> None:
    body = {"name": "ingest", "scopes": ["media:read"], **overrides}
    with pytest.raises(ValidationError):
        ServiceTokenCreate(**body)


def test_token_create_accepts_the_bounds() -> None:
    widest = ServiceTokenCreate(
        name="x" * 255,
        scopes=["media:submit", "media:read", "media:delete"],
        expires_in_days=365,
        rate_limit_per_minute=6000,
        max_concurrent_jobs=50,
    )
    assert (widest.expires_in_days, widest.rate_limit_per_minute, widest.max_concurrent_jobs) == (
        365,
        6000,
        50,
    )
    assert (
        ServiceTokenCreate(name="i", scopes=["media:read"], expires_in_days=1).expires_in_days == 1
    )


@pytest.mark.parametrize("hours", [-1, 169])
def test_rotate_grace_is_bounded(hours) -> None:
    with pytest.raises(ValidationError):
        ServiceTokenRotate(grace_period_hours=hours)


def test_account_name_is_required_and_bounded() -> None:
    with pytest.raises(ValidationError):
        ServiceAccountCreate(name="")
    assert ServiceAccountCreate(name="  ingest  ").name == "ingest"


def test_only_the_created_response_carries_the_token() -> None:
    assert "token" not in ServiceTokenResponse.model_fields
    assert "secret_hash" not in ServiceTokenResponse.model_fields
    assert "token" in ServiceTokenCreatedResponse.model_fields
    assert "id" not in ServiceTokenResponse.model_fields
