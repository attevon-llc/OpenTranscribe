"""``/system/capabilities`` reports the ceiling the upload endpoint enforces for the caller.

The browser pre-checks a file against ``max_upload_bytes``; the server refuses with
``effective_upload_ceiling(organization_id)``. When the capabilities body carried the global
value, a file over a lower per-tenant limit passed the pre-check and was refused only after the
whole upload. No database: the org lookup and the capability map are stubbed at their seams.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.api.endpoints.system import system
from app.core.config import settings
from app.services.organizations import tenant_limits
from app.services.organizations.tenant_limits import TenantUploadLimits
from app.services.organizations.tenant_limits import set_upload_limits_resolver
from tests.fixtures.state_resets import reset_resolvers

GLOBAL = 15 * 1024**3
TENANT = 2 * 1024**3
ORG_ID = 42


@pytest.fixture(autouse=True)
def _resolvers_restored():
    yield
    reset_resolvers()


@pytest.fixture
def _stubbed_capabilities(monkeypatch):
    from app.core import capabilities
    from app.services.access import platform_access

    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", GLOBAL)
    monkeypatch.setattr(capabilities, "get_capabilities_for_viewer", lambda *_: {})
    monkeypatch.setattr(platform_access, "tenancy_mode", lambda _db: SimpleNamespace(value="multi"))


def _call(*, user, org_id):
    """Run the handler for a caller whose token carries ``org_id`` (None = no org claim)."""
    identity = SimpleNamespace(org_id="org_ext") if org_id is not None else None
    request = MagicMock()
    request.state = SimpleNamespace(external_identity=identity)
    return system.get_system_capabilities(request, MagicMock(), db=MagicMock(), current_user=user)


@pytest.fixture
def _org_member(monkeypatch):
    from app.services.organizations import org_context

    monkeypatch.setattr(
        org_context, "find_active_org_by_external_id", lambda _db, _ext: SimpleNamespace(id=ORG_ID)
    )
    monkeypatch.setattr(
        org_context, "find_membership", lambda _db, _org, _uid: SimpleNamespace(role="org:member")
    )


def test_member_of_a_lower_ceiling_org_sees_that_ceiling(_stubbed_capabilities, _org_member):
    seen: list[int | None] = []

    def resolver(org_id):
        seen.append(org_id)
        return TenantUploadLimits(max_file_bytes=TENANT) if org_id == ORG_ID else None

    set_upload_limits_resolver(resolver)

    body = _call(user=SimpleNamespace(id=7), org_id=ORG_ID)

    assert body["max_upload_bytes"] == TENANT
    assert body["max_upload_bytes"] == tenant_limits.effective_upload_ceiling(ORG_ID).max_bytes
    assert ORG_ID in seen


def test_org_with_no_limit_and_anonymous_callers_see_the_global_ceiling(
    _stubbed_capabilities, _org_member
):
    set_upload_limits_resolver(
        lambda org_id: TenantUploadLimits(max_file_bytes=TENANT) if org_id == ORG_ID else None
    )

    assert _call(user=None, org_id=None)["max_upload_bytes"] == GLOBAL
    assert _call(user=SimpleNamespace(id=7), org_id=None)["max_upload_bytes"] == GLOBAL


def test_a_tier_ceiling_never_loosens_the_global_one(_stubbed_capabilities, _org_member):
    set_upload_limits_resolver(lambda _org: TenantUploadLimits(max_file_bytes=GLOBAL * 2))

    assert _call(user=SimpleNamespace(id=7), org_id=ORG_ID)["max_upload_bytes"] == GLOBAL


def test_unlimited_global_still_reports_none(_stubbed_capabilities, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", None)

    assert _call(user=None, org_id=None)["max_upload_bytes"] is None
