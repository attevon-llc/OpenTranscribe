"""One definition of the byte ceiling an ingest may move, shared by upload and every fetch (U-10).

``validate_file_size_for_tenant`` computed it inline and the server-side fetchers (watch
sources, MediaCMS, yt-dlp) each did their own thing or nothing. A tier ceiling only tightens
the global one.
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.services.organizations import tenant_limits
from app.services.organizations.tenant_limits import TenantUploadLimits
from app.services.organizations.tenant_limits import effective_upload_ceiling

GLOBAL = 15 * 1024**3


@pytest.fixture(autouse=True)
def _globals(monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", GLOBAL)
    monkeypatch.setattr(tenant_limits, "_upload_limits_resolver", lambda _org: None)


def _tier(max_bytes: int | None):
    return lambda org: TenantUploadLimits(max_file_bytes=max_bytes) if org else None


def test_without_a_tier_the_global_ceiling_applies():
    ceiling = effective_upload_ceiling(None)

    assert (ceiling.max_bytes, ceiling.from_tier) == (GLOBAL, False)


def test_a_tighter_tier_wins(monkeypatch):
    monkeypatch.setattr(tenant_limits, "_upload_limits_resolver", _tier(1000))

    ceiling = effective_upload_ceiling(7)

    assert (ceiling.max_bytes, ceiling.from_tier) == (1000, True)


def test_a_looser_tier_never_loosens_the_global_ceiling(monkeypatch):
    monkeypatch.setattr(tenant_limits, "_upload_limits_resolver", _tier(GLOBAL * 2))

    ceiling = effective_upload_ceiling(7)

    assert (ceiling.max_bytes, ceiling.from_tier) == (GLOBAL, False)


def test_no_global_ceiling_and_no_tier_is_unbounded(monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", None)

    assert effective_upload_ceiling(None).max_bytes is None


def test_a_tier_ceiling_applies_when_there_is_no_global_one(monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", None)
    monkeypatch.setattr(tenant_limits, "_upload_limits_resolver", _tier(500))

    assert effective_upload_ceiling(7).max_bytes == 500
