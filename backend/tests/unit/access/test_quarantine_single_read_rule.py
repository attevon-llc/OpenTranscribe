"""One quarantine read rule: exempt only where the platform role reached the row.

``PlatformBypass.user_is_admin`` is the bare role; ``allows()`` is whether that role may
act on THIS row (single mode: any admin; multi mode: only under a grant for the row's
tenant). Every quarantine read decision goes through ``takedown_predicates.quarantine_exempt``
/ ``is_unavailable_for`` / ``unavailable_list_exempt``; nothing derives the exemption from
the bare role.
"""

from __future__ import annotations

import ast
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path

import pytest

from app.models.media import MediaFile
from app.models.user import User
from app.services.access.platform_access import TenancyMode
from app.services.access.platform_bypass import PlatformBypass
from app.services.access.platform_bypass import SupportGrantView
from app.services.files.file_availability import is_unavailable_for
from app.services.files.file_availability import unavailable_list_exempt
from app.services.takedown.takedown_predicates import quarantine_exempt

APP_ROOT = Path(__file__).resolve().parents[3] / "app"


def _file(*, quarantined=True, org=7, owner=1, trashed=False) -> MediaFile:
    return MediaFile(
        is_quarantined=quarantined,
        deleted_at=datetime.now(UTC) if trashed else None,
        organization_id=org,
        user_id=owner,
        uuid="f-1",
        storage_path="media/x.wav",
        thumbnail_path="media/x.jpg",
    )


def _admin() -> User:
    return User(id=99, role="admin")


def _grant(org_id):
    return SupportGrantView(
        id=1,
        uuid="g-1",
        organization_id=org_id,
        subject_user_id=None,
        access_level="read",
        grant_mode="approved",
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )


@pytest.fixture(autouse=True)
def _no_use_rows(monkeypatch):
    monkeypatch.setattr(
        "app.services.access.support_access_service.record_use", lambda *a, **k: None
    )


class TestRuleTable:
    def test_single_mode_admin_is_exempt(self):
        bypass = PlatformBypass(user=_admin(), mode=TenancyMode.SINGLE)
        assert quarantine_exempt(bypass, _file()) is True
        assert is_unavailable_for(bypass, _file()) is False

    def test_multi_mode_admin_without_a_grant_is_not_exempt(self):
        bypass = PlatformBypass(user=_admin(), mode=TenancyMode.MULTI)
        assert bypass.user_is_admin is True
        assert quarantine_exempt(bypass, _file()) is False
        assert is_unavailable_for(bypass, _file()) is True

    def test_multi_mode_grant_exempts_only_its_own_tenant(self):
        bypass = PlatformBypass(user=_admin(), mode=TenancyMode.MULTI, grant=_grant(7))
        assert is_unavailable_for(bypass, _file(org=7)) is False
        assert is_unavailable_for(bypass, _file(org=8)) is True

    def test_a_non_admin_is_never_exempt(self):
        user = User(id=5, role="user")
        bypass = PlatformBypass(user=user, mode=TenancyMode.SINGLE)
        assert is_unavailable_for(bypass, _file()) is True

    def test_a_file_that_is_not_quarantined_is_never_hidden(self):
        bypass = PlatformBypass.none()
        assert is_unavailable_for(bypass, _file(quarantined=False)) is False

    def test_a_trashed_file_is_unavailable_even_to_a_reached_platform_role(self):
        """The trash has no review exemption: only the trash routes reach a trashed file."""
        single = PlatformBypass(user=_admin(), mode=TenancyMode.SINGLE)
        granted = PlatformBypass(user=_admin(), mode=TenancyMode.MULTI, grant=_grant(7))
        for bypass in (single, granted, PlatformBypass.none()):
            assert is_unavailable_for(bypass, _file(quarantined=False, trashed=True)) is True
            assert is_unavailable_for(bypass, _file(quarantined=True, trashed=True)) is True

    def test_list_form_follows_the_bypass_list_reach(self):
        single = PlatformBypass(user=_admin(), mode=TenancyMode.SINGLE)
        multi_bare = PlatformBypass(user=_admin(), mode=TenancyMode.MULTI)
        multi_org = PlatformBypass(user=_admin(), mode=TenancyMode.MULTI, grant=_grant(7))
        assert unavailable_list_exempt(single) is True
        assert unavailable_list_exempt(multi_bare) is False
        assert unavailable_list_exempt(multi_org) is True


class TestSetFileUrls:
    """``set_file_urls`` is the one place a thumbnail/download URL is stamped on a file."""

    def _stamp(self, bypass, monkeypatch):
        from app.api.endpoints.files.detail_response import set_file_urls

        monkeypatch.setenv("SKIP_S3", "true")
        row = _file()
        set_file_urls(row, bypass)
        return row

    def test_multi_mode_admin_without_a_grant_gets_no_urls(self, monkeypatch):
        row = self._stamp(PlatformBypass(user=_admin(), mode=TenancyMode.MULTI), monkeypatch)
        assert (row.download_url, row.thumbnail_url) == (None, None)

    def test_single_mode_admin_still_gets_urls(self, monkeypatch):
        row = self._stamp(PlatformBypass(user=_admin(), mode=TenancyMode.SINGLE), monkeypatch)
        assert row.download_url == "/api/files/f-1/prepare-download"
        assert row.thumbnail_url == "/api/files/f-1/thumbnail"


_EXEMPTION_KWARGS = {"is_admin", "include_quarantined", "platform_reached"}


def _mentions_user_is_admin(node: ast.AST, tainted: set[str]) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Attribute) and sub.attr == "user_is_admin":
            return True
        if isinstance(sub, ast.Name) and sub.id in tainted:
            return True
    return False


def _names_quarantine(node: ast.AST) -> bool:
    return any(
        (isinstance(n, ast.Name) and "quarantin" in n.id.lower())
        or (isinstance(n, ast.Attribute) and "quarantin" in n.attr.lower())
        for n in ast.walk(node)
    )


def find_role_derived_quarantine_args(source: str) -> list[tuple[int, str]]:
    """Quarantine exemptions derived from ``user_is_admin``: as an exemption keyword on any
    call, or as the test of an ``if`` / conditional expression that handles quarantined rows.
    """
    tree = ast.parse(source)
    findings: set[tuple[int, str]] = set()
    scopes: list[ast.AST] = [
        n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
    ]
    scopes.append(tree)
    for scope in scopes:
        tainted: set[str] = set()
        for stmt in ast.walk(scope):
            if isinstance(stmt, ast.Assign) and _mentions_user_is_admin(stmt.value, set()):
                tainted |= {t.id for t in stmt.targets if isinstance(t, ast.Name)}
        for node in ast.walk(scope):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", "?")
                for kw in node.keywords:
                    if kw.arg in _EXEMPTION_KWARGS and _mentions_user_is_admin(kw.value, tainted):
                        findings.add((node.lineno, f"{name}({kw.arg}=)"))
            elif isinstance(node, ast.If | ast.IfExp):
                body = [node.body] if isinstance(node.body, ast.AST) else node.body
                rest = [node.orelse] if isinstance(node.orelse, ast.AST) else node.orelse
                if _mentions_user_is_admin(node.test, tainted) and any(
                    _names_quarantine(part) for part in [*body, *rest]
                ):
                    findings.add((node.lineno, "conditional"))
    return sorted(findings)


def test_no_quarantine_predicate_takes_its_exemption_from_the_bare_role():
    offenders = []
    for path in sorted(APP_ROOT.rglob("*.py")):
        for line, name in find_role_derived_quarantine_args(path.read_text()):
            offenders.append(f"{path.relative_to(APP_ROOT)}:{line} {name}")
    assert offenders == [], (
        "derive the exemption with takedown_predicates.quarantine_exempt / "
        "file_availability.is_unavailable_for / unavailable_list_exempt, or pass "
        f"platform_reached=bypass.allows(...), not user_is_admin: {offenders}"
    )


class TestGuardDetector:
    def test_fires_on_a_direct_attribute(self):
        src = "def f(ctx, m):\n    return is_unavailable(m, is_admin=ctx.bypass.user_is_admin)\n"
        assert find_role_derived_quarantine_args(src) == [(2, "is_unavailable(is_admin=)")]

    def test_fires_through_a_local_variable(self):
        src = (
            "def f(ctx, q):\n"
            "    allowed = ctx.bypass.user_is_admin\n"
            "    return exclude_unavailable(q, include_quarantined=allowed)\n"
        )
        assert find_role_derived_quarantine_args(src) == [
            (3, "exclude_unavailable(include_quarantined=)")
        ]

    def test_fires_on_a_conditional_that_skips_the_quarantine_lookup(self):
        src = (
            "def f(ctx):\n"
            "    q = [] if ctx.bypass.user_is_admin else _quarantined_file_uuids()\n"
            "    if not ctx.bypass.user_is_admin:\n"
            "        drop_quarantined_hits()\n"
        )
        assert find_role_derived_quarantine_args(src) == [(2, "conditional"), (3, "conditional")]

    def test_fires_on_a_service_function_keyword(self):
        src = (
            "def f(ctx, catalog, tag_uuid):\n"
            "    return catalog.files_of(tag_uuid, include_quarantined=ctx.bypass.user_is_admin)\n"
        )
        assert find_role_derived_quarantine_args(src) == [(2, "files_of(include_quarantined=)")]

    def test_fires_on_the_platform_reached_keyword(self):
        src = "def f(ctx, m):\n    return is_unavailable(m, platform_reached=ctx.bypass.user_is_admin)\n"
        assert find_role_derived_quarantine_args(src) == [(2, "is_unavailable(platform_reached=)")]

    def test_stays_quiet_for_the_shared_helper_and_literals(self):
        src = (
            "def f(ctx, q, m):\n"
            "    a = is_unavailable(m)\n"
            "    return exclude_unavailable(q, include_quarantined=unavailable_list_exempt(ctx.bypass))\n"
        )
        assert find_role_derived_quarantine_args(src) == []
