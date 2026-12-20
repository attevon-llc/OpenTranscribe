"""The 14 routes served only where the ``organizations`` capability is on.

Class M of the route-has-a-caller verdict table: support-access (9), organization erasure of
a member, of the organization and of one file (3), the organization's erasure receipts (1) and
the ownership transfer (1). With the capability ON each one is driven in process through the
real dependency chain (bearer token, lifecycle gates, ``require_org_admin`` / ``require_org_owner``,
the router's capability gate) and must be deny-by-default: no token is 401, the wrong role is 403,
another tenant's object is the same 404 as a missing one. With the capability OFF (this build)
every route answers 404 to the most privileged caller, so a probe learns nothing.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from unittest.mock import Mock
from unittest.mock import patch

import pytest

from app.core.capabilities import reset_capability_resolver
from app.models.erasure import ErasureLedgerEntry
from app.models.erasure import ErasureReceipt
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.organization import OrganizationMembership
from app.models.support_access import SupportAccessUse
from app.schemas.erasure_receipt import ErasureReceiptResponse
from app.schemas.scheduled_erasure import ScheduledErasureReceipt
from app.schemas.support_access import GrantPage
from app.schemas.support_access import SupportGrantOut
from app.schemas.support_access import UsePage
from tests.fixtures.support_world import PASSWORD
from tests.fixtures.support_world import login_headers
from tests.fixtures.support_world import make_user

REAUTH = {"password": PASSWORD}
MISSING = "00000000-0000-4000-8000-000000000000"
PAGE_ROUTES = (
    "/api/org-admin/support-access",
    "/api/users/me/support-access",
)

# --------------------------------------------------------------------------------------------
# Helpers over the shared multi-tenant world (org + org admin who owns it + other_org).
# --------------------------------------------------------------------------------------------


def _member(w, role: str, label: str):
    """A committed user of ``w.org`` with ``role`` (``org:admin`` or ``org:member``) and a login."""
    user = make_user(w.db, role="user", label=label)
    w.db.add(OrganizationMembership(organization_id=w.org.id, user_id=user.id, role=role))
    w.db.commit()
    w.roles[user.id] = (w.org.id, role)
    return user, login_headers(w.client, user)


def _use_rows(w, grant_uuid: str, count: int) -> None:
    from app.models.support_access import SupportAccessGrant

    grant = w.db.query(SupportAccessGrant).filter(SupportAccessGrant.uuid == grant_uuid).one()
    for i in range(count):
        w.db.add(
            SupportAccessUse(
                grant_id=grant.id,
                occurred_at=datetime.now(UTC),
                method="GET",
                route=f"/api/files/{{file_uuid}}/{i}",
                need="read",
            )
        )
    w.db.commit()


def _walk(client, url, headers, limit):
    """Follow ``next_cursor`` to the end; return every item and the page count."""
    items, pages, cursor = [], 0, None
    while True:
        params = {"limit": limit, **({"cursor": cursor} if cursor else {})}
        response = client.get(url, headers=headers, params=params)
        assert response.status_code == 200, response.text
        body = response.json()
        assert len(body["items"]) <= limit
        items += body["items"]
        pages += 1
        cursor = body["next_cursor"]
        if not cursor:
            return items, pages
        assert pages < 20, "the cursor never ends"


# --------------------------------------------------------------------------------------------
# Support access: 9 routes
# --------------------------------------------------------------------------------------------


class TestSupportAccessRoutes:
    # -- happy path and response model -------------------------------------------------------

    def test_org_admin_lists_approves_and_denies_the_tenants_grants(self, support_world):
        w = support_world
        first = w.request()
        second = w.request()

        listing = w.client.get("/api/org-admin/support-access", headers=w.org_admin_headers)
        assert listing.status_code == 200, listing.text
        page = GrantPage.model_validate(listing.json())
        assert {g.uuid for g in page.items} == {first["uuid"], second["uuid"]}

        approved = w.client.post(
            f"/api/org-admin/support-access/{first['uuid']}/approve",
            headers=w.org_admin_headers,
            json={},
        )
        assert approved.status_code == 200, approved.text
        assert SupportGrantOut.model_validate(approved.json()).status == "active"

        denied = w.client.post(
            f"/api/org-admin/support-access/{second['uuid']}/deny",
            headers=w.org_admin_headers,
            json={"note": "not now"},
        )
        assert denied.status_code == 200, denied.text
        assert SupportGrantOut.model_validate(denied.json()).status == "denied"

        uses = w.client.get(
            f"/api/org-admin/support-access/{first['uuid']}/uses", headers=w.org_admin_headers
        )
        assert uses.status_code == 200, uses.text
        UsePage.model_validate(uses.json())

    def test_a_person_lists_approves_denies_and_reads_the_uses_on_their_own_workspace(
        self, support_world
    ):
        w = support_world
        first = w.request(subject_user_uuid=str(w.owner.uuid))
        second = w.request(subject_user_uuid=str(w.owner.uuid))

        listing = w.client.get("/api/users/me/support-access", headers=w.owner_headers)
        assert listing.status_code == 200, listing.text
        page = GrantPage.model_validate(listing.json())
        assert {g.uuid for g in page.items} == {first["uuid"], second["uuid"]}

        approved = w.client.post(
            f"/api/users/me/support-access/{first['uuid']}/approve",
            headers=w.owner_headers,
            json={},
        )
        assert approved.status_code == 200, approved.text
        assert SupportGrantOut.model_validate(approved.json()).status == "active"

        denied = w.client.post(
            f"/api/users/me/support-access/{second['uuid']}/deny", headers=w.owner_headers, json={}
        )
        assert denied.status_code == 200, denied.text
        assert SupportGrantOut.model_validate(denied.json()).status == "denied"

        uses = w.client.get(
            f"/api/users/me/support-access/{first['uuid']}/uses", headers=w.owner_headers
        )
        assert uses.status_code == 200, uses.text
        UsePage.model_validate(uses.json())

    def test_the_support_admin_reads_the_uses_of_their_own_grant(self, support_world):
        w = support_world
        grant = w.request()
        response = w.client.get(
            f"/api/support-access/grants/{grant['uuid']}/uses", headers=w.admin_headers
        )
        assert response.status_code == 200, response.text
        UsePage.model_validate(response.json())

    # -- 401: no credentials -----------------------------------------------------------------

    @pytest.mark.parametrize(
        ("method", "template"),
        [
            ("get", "/api/support-access/grants/{g}/uses"),
            ("get", "/api/org-admin/support-access"),
            ("get", "/api/org-admin/support-access/{g}/uses"),
            ("post", "/api/org-admin/support-access/{g}/approve"),
            ("post", "/api/org-admin/support-access/{g}/deny"),
            ("get", "/api/users/me/support-access"),
            ("get", "/api/users/me/support-access/{g}/uses"),
            ("post", "/api/users/me/support-access/{g}/approve"),
            ("post", "/api/users/me/support-access/{g}/deny"),
        ],
    )
    def test_no_credentials_is_401_and_changes_nothing(self, support_world, method, template):
        w = support_world
        grant = w.request()
        w.client.cookies.clear()  # logins above left a session cookie in the jar
        response = getattr(w.client, method)(template.format(g=grant["uuid"]))
        assert response.status_code == 401, response.text
        assert w.row(grant["uuid"]).decided_at is None

    # -- 403: wrong role ---------------------------------------------------------------------

    @pytest.mark.parametrize(
        ("method", "template"),
        [
            ("get", "/api/org-admin/support-access"),
            ("get", "/api/org-admin/support-access/{g}/uses"),
            ("post", "/api/org-admin/support-access/{g}/approve"),
            ("post", "/api/org-admin/support-access/{g}/deny"),
        ],
    )
    @pytest.mark.parametrize("who", ["outsider", "org_member", "platform_admin", "super_admin"])
    def test_only_an_org_admin_may_use_the_tenant_routes(
        self, support_world, method, template, who
    ):
        """A person outside any organization, a plain member, and even platform staff are 403."""
        w = support_world
        grant = w.request()
        headers = {
            "outsider": w.owner_headers,
            "org_member": _member(w, "org:member", "plain")[1],
            "platform_admin": w.admin_headers,
            "super_admin": w.super_headers,
        }[who]
        response = getattr(w.client, method)(template.format(g=grant["uuid"]), headers=headers)
        assert response.status_code == 403, response.text
        assert w.row(grant["uuid"]).decided_at is None

    def test_a_plain_user_may_not_read_the_staff_use_log(self, support_world):
        w = support_world
        grant = w.request()
        response = w.client.get(
            f"/api/support-access/grants/{grant['uuid']}/uses", headers=w.owner_headers
        )
        assert response.status_code == 403, response.text

    def test_a_removed_org_admin_loses_the_tenant_routes(self, support_world):
        w = support_world
        grant = w.request()
        w.roles[w.org_admin.id] = (w.org.id, "org:member")
        response = w.client.post(
            f"/api/org-admin/support-access/{grant['uuid']}/approve",
            headers=w.org_admin_headers,
            json={},
        )
        assert response.status_code == 403, response.text
        assert w.row(grant["uuid"]).decided_at is None

    # -- 404: another tenant's / person's object ---------------------------------------------

    @pytest.mark.parametrize(
        ("method", "template"),
        [
            ("get", "/api/org-admin/support-access/{g}/uses"),
            ("post", "/api/org-admin/support-access/{g}/approve"),
            ("post", "/api/org-admin/support-access/{g}/deny"),
        ],
    )
    def test_another_tenants_grant_is_the_same_404_as_a_missing_one(
        self, support_world, method, template
    ):
        w = support_world
        foreign = w.request(org=w.other_org)
        personal = w.request(subject_user_uuid=str(w.owner.uuid))
        seen = [
            getattr(w.client, method)(template.format(g=target), headers=w.org_admin_headers)
            for target in (foreign["uuid"], personal["uuid"], MISSING, "not-a-uuid")
        ]
        assert {r.status_code for r in seen} == {404}, [r.text for r in seen]
        assert len({r.text for r in seen}) == 1, "the four refusals are indistinguishable"
        assert w.row(foreign["uuid"]).decided_at is None
        assert w.row(personal["uuid"]).decided_at is None

    def test_the_tenant_list_never_shows_another_tenants_or_a_personal_grant(self, support_world):
        w = support_world
        mine = w.request()
        w.request(org=w.other_org)
        w.request(subject_user_uuid=str(w.owner.uuid))
        page = w.client.get("/api/org-admin/support-access", headers=w.org_admin_headers).json()
        assert [g["uuid"] for g in page["items"]] == [mine["uuid"]]

    @pytest.mark.parametrize(
        ("method", "template"),
        [
            ("get", "/api/users/me/support-access/{g}/uses"),
            ("post", "/api/users/me/support-access/{g}/approve"),
            ("post", "/api/users/me/support-access/{g}/deny"),
        ],
    )
    def test_someone_elses_workspace_grant_is_404_on_the_personal_routes(
        self, support_world, method, template
    ):
        w = support_world
        theirs = w.request(subject_user_uuid=str(w.owner.uuid))
        tenant = w.request()
        for headers in (w.org_admin_headers, w.super_headers):
            for target in (theirs["uuid"], tenant["uuid"], MISSING):
                response = getattr(w.client, method)(template.format(g=target), headers=headers)
                assert response.status_code == 404, response.text
        assert w.row(theirs["uuid"]).decided_at is None
        assert w.row(tenant["uuid"]).decided_at is None

    def test_the_personal_list_shows_only_the_callers_own_workspace(self, support_world):
        w = support_world
        w.request(subject_user_uuid=str(w.owner.uuid))
        w.request()
        for headers in (w.org_admin_headers, w.super_headers):
            page = w.client.get("/api/users/me/support-access", headers=headers).json()
            assert page["items"] == []

    def test_another_support_admins_grant_use_log_is_404_but_super_admin_may_read_it(
        self, support_world
    ):
        w = support_world
        grant = w.request()
        stranger = make_user(w.db, role="admin", label="stranger")
        url = f"/api/support-access/grants/{grant['uuid']}/uses"
        refused = w.client.get(url, headers=login_headers(w.client, stranger))
        missing = w.client.get(
            f"/api/support-access/grants/{MISSING}/uses",
            headers=login_headers(w.client, stranger),
        )
        assert refused.status_code == missing.status_code == 404
        assert refused.json() == missing.json()
        assert w.client.get(url, headers=w.super_headers).status_code == 200

    # -- a decision is final: the routes cannot be replayed ----------------------------------

    def test_a_decided_grant_cannot_be_decided_again_through_either_route(self, support_world):
        w = support_world
        grant = w.request()
        w.approve(grant["uuid"])
        again = w.client.post(
            f"/api/org-admin/support-access/{grant['uuid']}/deny",
            headers=w.org_admin_headers,
            json={},
        )
        assert again.status_code == 409, again.text
        assert (
            SupportGrantOut.model_validate(
                w.client.get(
                    "/api/org-admin/support-access?status=active", headers=w.org_admin_headers
                ).json()["items"][0]
            ).status
            == "active"
        )

    # -- cursor paging: bounded, no row twice, none skipped ----------------------------------

    @pytest.mark.parametrize("url", PAGE_ROUTES)
    def test_grant_lists_page_without_repeating_or_skipping(self, support_world, url):
        w = support_world
        target = {} if "org-admin" in url else {"subject_user_uuid": str(w.owner.uuid)}
        headers = w.org_admin_headers if "org-admin" in url else w.owner_headers
        made = [w.request(**target)["uuid"] for _ in range(5)]
        items, pages = _walk(w.client, url, headers, limit=2)
        seen = [g["uuid"] for g in items]
        assert pages == 3
        assert sorted(seen) == sorted(made), "every row exactly once"
        assert len(set(seen)) == len(seen)

    @pytest.mark.parametrize(
        "route",
        [
            "/api/support-access/grants/{g}/uses",
            "/api/org-admin/support-access/{g}/uses",
            "/api/users/me/support-access/{g}/uses",
        ],
    )
    def test_use_logs_page_without_repeating_or_skipping(self, support_world, route):
        w = support_world
        personal = route.startswith("/api/users/me")
        grant = w.request(**({"subject_user_uuid": str(w.owner.uuid)} if personal else {}))
        _use_rows(w, grant["uuid"], 5)
        headers = (
            w.owner_headers
            if personal
            else w.org_admin_headers
            if "org-admin" in route
            else w.admin_headers
        )
        items, pages = _walk(w.client, route.format(g=grant["uuid"]), headers, limit=2)
        assert pages == 3
        assert len(items) == 5
        assert len({i["route"] for i in items}) == 5, "no use row appears twice"

    @pytest.mark.parametrize("url", PAGE_ROUTES)
    @pytest.mark.parametrize("limit", [0, 101, -1])
    def test_page_size_is_bounded(self, support_world, url, limit):
        w = support_world
        headers = w.org_admin_headers if "org-admin" in url else w.owner_headers
        response = w.client.get(url, headers=headers, params={"limit": limit})
        assert response.status_code == 422, response.text

    @pytest.mark.parametrize("url", PAGE_ROUTES)
    def test_a_forged_cursor_is_refused_not_trusted(self, support_world, url):
        w = support_world
        headers = w.org_admin_headers if "org-admin" in url else w.owner_headers
        response = w.client.get(url, headers=headers, params={"cursor": "not-a-cursor"})
        assert response.status_code == 422, response.text


# --------------------------------------------------------------------------------------------
# Organization erasure: member, organization, file; receipts
# --------------------------------------------------------------------------------------------


def _file_in(w, org: Organization | None, owner=None) -> str:
    media = MediaFile(
        uuid=uuid_pkg.uuid4(),
        filename="org-erase-test.wav",
        storage_path=f"media/org-erase-{uuid_pkg.uuid4().hex}.wav",
        content_type="audio/wav",
        file_size=1,
        user_id=(owner or w.owner).id,
        organization_id=org.id if org else None,
        status="completed",
    )
    w.db.add(media)
    w.db.commit()
    return str(media.uuid)


def _ledger(w, *, org: Organization, subject_type: str) -> ErasureLedgerEntry:
    row = ErasureLedgerEntry(
        subject_type=subject_type,
        subject_user_id=987001 if subject_type == "org_member" else None,
        subject_organization_id=org.id,
        subject_organization_uuid=org.uuid,
        status="complete",
        actor_kind="org_admin",
        sla_due_at=datetime.now(UTC),
        counters={},
    )
    w.db.add(row)
    w.db.commit()
    w.db.refresh(row)
    w.db.add(
        ErasureReceipt(
            ledger_entry_id=row.id,
            attempt=1,
            phase="immediate",
            outcome="verified",
            deleted={"pg.media_file": 1},
            de_attributed={},
            retained={},
            ttl={},
            residual={},
            unverified={},
            inventory_version=1,
            digest="c" * 64,
        )
    )
    w.db.commit()
    return row


def _open_erasures(w, org: Organization) -> int:
    w.db.expire_all()
    return int(
        w.db.query(ErasureLedgerEntry)
        .filter(ErasureLedgerEntry.subject_organization_id == org.id)
        .count()
    )


@pytest.fixture
def journal(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)


@pytest.mark.usefixtures("journal")
class TestOrgErasureRoutes:
    ERASE_ORG = "/api/org-admin/gdpr/erase-organization?confirm=true"

    # -- erase-user -------------------------------------------------------------------------

    def test_org_admin_schedules_a_member_erasure_and_gets_a_receipt(self, support_world):
        w = support_world
        member, _headers = _member(w, "org:member", "victim")
        response = w.client.post(
            f"/api/org-admin/gdpr/erase-user/{member.uuid}",
            headers=w.org_admin_headers,
            json=REAUTH,
        )
        assert response.status_code == 202, response.text
        receipt = ScheduledErasureReceipt.model_validate(response.json())
        assert receipt.subject_type == "org_member"
        assert receipt.scheduled_for is not None and receipt.scheduled_for > receipt.requested_at
        assert str(receipt.subject_user_uuid) == str(member.uuid)

    def test_erase_user_without_credentials_is_401(self, support_world):
        w = support_world
        member, _ = _member(w, "org:member", "victim")
        w.client.cookies.clear()
        response = w.client.post(f"/api/org-admin/gdpr/erase-user/{member.uuid}", json=REAUTH)
        assert response.status_code == 401, response.text
        assert _open_erasures(w, w.org) == 0

    @pytest.mark.parametrize("who", ["outsider", "org_member", "platform_admin", "super_admin"])
    def test_erase_user_is_for_org_admins_only(self, support_world, who):
        w = support_world
        victim, _ = _member(w, "org:member", "victim")
        headers = {
            "outsider": w.owner_headers,
            "org_member": _member(w, "org:member", "plain")[1],
            "platform_admin": w.admin_headers,
            "super_admin": w.super_headers,
        }[who]
        response = w.client.post(
            f"/api/org-admin/gdpr/erase-user/{victim.uuid}", headers=headers, json=REAUTH
        )
        assert response.status_code == 403, response.text
        assert _open_erasures(w, w.org) == 0

    def test_erase_user_refuses_a_user_outside_the_callers_organization(self, support_world):
        """A user of another organization, or of none, is refused; nothing is scheduled.

        Another organization's user, a user of none and an unknown uuid are one answer, status
        and body: the route is no oracle for which user uuids exist.
        """
        w = support_world
        elsewhere = make_user(w.db, role="user", label="elsewhere")
        w.db.add(
            OrganizationMembership(
                organization_id=w.other_org.id, user_id=elsewhere.id, role="org:member"
            )
        )
        w.db.commit()
        seen = [
            w.client.post(
                f"/api/org-admin/gdpr/erase-user/{target}",
                headers=w.org_admin_headers,
                json=REAUTH,
            )
            for target in (elsewhere.uuid, w.owner.uuid, MISSING)
        ]
        assert {r.status_code for r in seen} == {403}, [r.text for r in seen]
        assert len({r.text for r in seen}) == 1, "the three refusals are indistinguishable"
        assert _open_erasures(w, w.org) == 0
        assert _open_erasures(w, w.other_org) == 0

    def test_erase_user_needs_a_valid_reauth(self, support_world):
        w = support_world
        victim, _ = _member(w, "org:member", "victim")
        response = w.client.post(
            f"/api/org-admin/gdpr/erase-user/{victim.uuid}",
            headers=w.org_admin_headers,
            json={"password": "wrong-password"},
        )
        assert response.status_code == 403, response.text
        assert _open_erasures(w, w.org) == 0

    # -- erase-organization ------------------------------------------------------------------

    def test_the_owner_schedules_the_organization_erasure_only_with_confirm(self, support_world):
        w = support_world
        unconfirmed = w.client.post(
            "/api/org-admin/gdpr/erase-organization", headers=w.org_admin_headers, json=REAUTH
        )
        assert unconfirmed.status_code == 400, unconfirmed.text
        assert _open_erasures(w, w.org) == 0

        response = w.client.post(self.ERASE_ORG, headers=w.org_admin_headers, json=REAUTH)
        assert response.status_code == 202, response.text
        receipt = ScheduledErasureReceipt.model_validate(response.json())
        assert receipt.subject_type == "organization"
        assert _open_erasures(w, w.org) == 1
        assert _open_erasures(w, w.other_org) == 0, "only the caller's own organization"

    def test_erase_organization_without_credentials_is_401(self, support_world):
        w = support_world
        w.client.cookies.clear()
        response = w.client.post(self.ERASE_ORG, json=REAUTH)
        assert response.status_code == 401, response.text
        assert _open_erasures(w, w.org) == 0

    @pytest.mark.parametrize("who", ["outsider", "org_member", "platform_admin", "super_admin"])
    def test_erase_organization_is_refused_to_everyone_but_the_owner(self, support_world, who):
        w = support_world
        headers = {
            "outsider": w.owner_headers,
            "org_member": _member(w, "org:member", "plain")[1],
            "platform_admin": w.admin_headers,
            "super_admin": w.super_headers,
        }[who]
        response = w.client.post(self.ERASE_ORG, headers=headers, json=REAUTH)
        assert response.status_code == 403, response.text
        assert _open_erasures(w, w.org) == 0

    def test_an_admin_who_is_not_the_owner_cannot_schedule_it(self, support_world):
        w = support_world
        _admin, headers = _member(w, "org:admin", "second_admin")
        response = w.client.post(self.ERASE_ORG, headers=headers, json=REAUTH)
        assert response.status_code == 403, response.text
        assert response.json()["detail"]["code"] == "org_owner_only"
        assert _open_erasures(w, w.org) == 0

    def test_the_owner_of_another_organization_never_reaches_this_one(self, support_world):
        """An owner schedules the erasure of THEIR organization; the target is never a parameter."""
        w = support_world
        w.roles[w.org_admin.id] = (w.other_org.id, "org:admin")
        w.other_org.owner_user_id = w.org_admin.id
        w.db.commit()
        response = w.client.post(self.ERASE_ORG, headers=w.org_admin_headers, json=REAUTH)
        assert response.status_code == 202, response.text
        assert _open_erasures(w, w.org) == 0
        assert _open_erasures(w, w.other_org) == 1

    def test_erase_organization_needs_a_valid_reauth(self, support_world):
        w = support_world
        response = w.client.post(
            self.ERASE_ORG, headers=w.org_admin_headers, json={"password": "wrong-password"}
        )
        assert response.status_code == 403, response.text
        assert _open_erasures(w, w.org) == 0

    # -- erase-file --------------------------------------------------------------------------

    def _erase(self, w, file_uuid, headers=None):
        # The destroy stages are stubbed: this file proves who may call and which file is
        # reachable. That the ledger entry and receipt rows are written is proved, unstubbed at
        # the ledger, by ``test_erasure_receipts_api.py::test_erase_file_goes_through_the_ledger_and_returns_a_receipt``
        # and ``test_org_admin_erase_file_writes_an_erasure_audit_event_in_its_organization``.
        flow = Mock(
            begin=Mock(return_value=(object(), {})),
            finish=Mock(
                side_effect=lambda *a: a[-1].__setitem__("receipt", {"outcome": "verified"})
            ),
        )
        with (
            patch(
                "app.services.privacy.gdpr_erasure_steps.purge_media_file",
                return_value={"deleted": True, "residual_errors": []},
            ) as purge,
            patch("app.services.privacy.gdpr_erasure_service.receipt_flow", flow),
            patch("app.services.privacy.gdpr_erasure_service.erase_extras"),
        ):
            response = w.client.post(
                f"/api/org-admin/gdpr/erase-file/{file_uuid}",
                headers=headers or w.org_admin_headers,
            )
        return response, purge

    def test_org_admin_erases_one_recording_of_the_organization(self, support_world):
        w = support_world
        response, purge = self._erase(w, w.file.uuid)
        assert response.status_code == 200, response.text
        assert purge.call_count == 1
        assert "ledger_uuid" in response.json()

    def test_erase_file_without_credentials_is_401_and_destroys_nothing(self, support_world):
        w = support_world
        w.client.cookies.clear()
        response = w.client.post(f"/api/org-admin/gdpr/erase-file/{w.file.uuid}")
        assert response.status_code == 401, response.text

    @pytest.mark.parametrize("who", ["outsider", "org_member", "platform_admin", "super_admin"])
    def test_erase_file_is_for_org_admins_only(self, support_world, who):
        w = support_world
        headers = {
            "outsider": w.owner_headers,
            "org_member": _member(w, "org:member", "plain")[1],
            "platform_admin": w.admin_headers,
            "super_admin": w.super_headers,
        }[who]
        response, purge = self._erase(w, w.file.uuid, headers)
        assert response.status_code == 403, response.text
        assert purge.call_count == 0

    def test_another_tenants_or_personal_or_missing_file_is_the_same_404(self, support_world):
        w = support_world
        outcomes = []
        for target in (w.other_org_file.uuid, w.personal_file.uuid, MISSING):
            response, purge = self._erase(w, target)
            assert purge.call_count == 0, "nothing is destroyed"
            outcomes.append((response.status_code, response.text))
        assert {code for code, _ in outcomes} == {404}
        assert len({text for _, text in outcomes}) == 1

    def test_a_quarantined_file_is_the_same_404_for_the_org_admin(self, support_world):
        w = support_world
        from app.services.files import file_availability

        with patch.object(file_availability, "is_quarantine_hidden_for", return_value=True):
            response, purge = self._erase(w, w.file.uuid)
        assert response.status_code == 404, response.text
        assert purge.call_count == 0

    # -- receipts ----------------------------------------------------------------------------

    def test_org_admin_reads_the_receipts_of_the_organizations_erasure(self, support_world):
        w = support_world
        entry = _ledger(w, org=w.org, subject_type="org_member")
        response = w.client.get(
            f"/api/org-admin/gdpr/erasures/{entry.uuid}/receipts", headers=w.org_admin_headers
        )
        assert response.status_code == 200, response.text
        [receipt] = [ErasureReceiptResponse.model_validate(r) for r in response.json()]
        assert receipt.ledger_uuid == entry.uuid

    def test_receipts_without_credentials_are_401(self, support_world):
        w = support_world
        entry = _ledger(w, org=w.org, subject_type="org_member")
        w.client.cookies.clear()
        response = w.client.get(f"/api/org-admin/gdpr/erasures/{entry.uuid}/receipts")
        assert response.status_code == 401, response.text

    @pytest.mark.parametrize("who", ["outsider", "org_member", "platform_admin", "super_admin"])
    def test_receipts_are_for_org_admins_only(self, support_world, who):
        w = support_world
        entry = _ledger(w, org=w.org, subject_type="org_member")
        headers = {
            "outsider": w.owner_headers,
            "org_member": _member(w, "org:member", "plain")[1],
            "platform_admin": w.admin_headers,
            "super_admin": w.super_headers,
        }[who]
        response = w.client.get(
            f"/api/org-admin/gdpr/erasures/{entry.uuid}/receipts", headers=headers
        )
        assert response.status_code == 403, response.text

    def test_another_organizations_receipts_are_the_same_404_as_a_missing_ledger(
        self, support_world
    ):
        w = support_world
        foreign = _ledger(w, org=w.other_org, subject_type="org_member")
        whole = _ledger(w, org=w.org, subject_type="organization")
        seen = [
            w.client.get(
                f"/api/org-admin/gdpr/erasures/{target}/receipts", headers=w.org_admin_headers
            )
            for target in (foreign.uuid, whole.uuid, MISSING)
        ]
        assert {r.status_code for r in seen} == {404}, [r.text for r in seen]
        assert len({r.text for r in seen}) == 1


# --------------------------------------------------------------------------------------------
# Ownership transfer
# --------------------------------------------------------------------------------------------


class TestOwnershipTransferRoute:
    URL = "/api/org-admin/ownership/transfer"

    def test_the_owner_hands_over_and_the_receipt_names_the_new_owner(self, support_world):
        w = support_world
        heir, _ = _member(w, "org:admin", "heir")
        response = w.client.post(
            self.URL, headers=w.org_admin_headers, json={"to_user_uuid": str(heir.uuid)}
        )
        assert response.status_code == 200, response.text
        assert response.json() == {"owner_user_uuid": str(heir.uuid)}
        w.db.expire_all()
        assert w.db.get(Organization, w.org.id).owner_user_id == heir.id

    def test_without_credentials_is_401_and_nothing_moves(self, support_world):
        w = support_world
        heir, _ = _member(w, "org:admin", "heir")
        w.client.cookies.clear()
        response = w.client.post(self.URL, json={"to_user_uuid": str(heir.uuid)})
        assert response.status_code == 401, response.text
        w.db.expire_all()
        assert w.db.get(Organization, w.org.id).owner_user_id == w.org_admin.id

    @pytest.mark.parametrize("who", ["outsider", "org_member", "platform_admin", "super_admin"])
    def test_only_the_owner_may_hand_over(self, support_world, who):
        w = support_world
        heir, _ = _member(w, "org:admin", "heir")
        headers = {
            "outsider": w.owner_headers,
            "org_member": _member(w, "org:member", "plain")[1],
            "platform_admin": w.admin_headers,
            "super_admin": w.super_headers,
        }[who]
        response = w.client.post(self.URL, headers=headers, json={"to_user_uuid": str(heir.uuid)})
        assert response.status_code == 403, response.text
        w.db.expire_all()
        assert w.db.get(Organization, w.org.id).owner_user_id == w.org_admin.id

    def test_an_admin_who_is_not_the_owner_is_refused(self, support_world):
        w = support_world
        other_admin, headers = _member(w, "org:admin", "second_admin")
        response = w.client.post(
            self.URL, headers=headers, json={"to_user_uuid": str(other_admin.uuid)}
        )
        assert response.status_code == 403, response.text
        assert response.json()["detail"]["code"] == "org_owner_only"

    def test_another_tenants_user_and_an_unknown_user_get_one_uniform_refusal(self, support_world):
        """A target outside the organization is not told apart from a missing one (409, never 200)."""
        w = support_world
        elsewhere = make_user(w.db, role="user", label="elsewhere")
        w.db.add(
            OrganizationMembership(
                organization_id=w.other_org.id, user_id=elsewhere.id, role="org:admin"
            )
        )
        w.db.commit()
        seen = [
            w.client.post(self.URL, headers=w.org_admin_headers, json={"to_user_uuid": str(target)})
            for target in (elsewhere.uuid, w.owner.uuid, MISSING)
        ]
        assert {r.status_code for r in seen} == {409}, [r.text for r in seen]
        assert {r.json()["detail"]["code"] for r in seen} == {"not_an_org_admin"}
        w.db.expire_all()
        assert w.db.get(Organization, w.org.id).owner_user_id == w.org_admin.id

    def test_a_malformed_target_is_422(self, support_world):
        w = support_world
        response = w.client.post(
            self.URL, headers=w.org_admin_headers, json={"to_user_uuid": "not-a-uuid"}
        )
        assert response.status_code == 422, response.text


# --------------------------------------------------------------------------------------------
# Capability OFF (this build): every route is a 404, even for the most privileged caller
# --------------------------------------------------------------------------------------------

ROUTERS_OFF = {
    "support-access": [
        ("get", "/api/support-access/grants/{g}/uses"),
        ("get", "/api/org-admin/support-access"),
        ("get", "/api/org-admin/support-access/{g}/uses"),
        ("post", "/api/org-admin/support-access/{g}/approve"),
        ("post", "/api/org-admin/support-access/{g}/deny"),
        ("get", "/api/users/me/support-access"),
        ("get", "/api/users/me/support-access/{g}/uses"),
        ("post", "/api/users/me/support-access/{g}/approve"),
        ("post", "/api/users/me/support-access/{g}/deny"),
    ],
    "org-erasure": [
        ("post", "/api/org-admin/gdpr/erase-user/{g}"),
        ("post", "/api/org-admin/gdpr/erase-organization?confirm=true"),
    ],
    "erasure-receipts": [
        ("post", "/api/org-admin/gdpr/erase-file/{g}"),
        ("get", "/api/org-admin/gdpr/erasures/{g}/receipts"),
    ],
    "ownership": [("post", "/api/org-admin/ownership/transfer")],
}


def _body(method: str) -> dict:
    return {"json": {}} if method == "post" else {}


def _off_status(*, template: str) -> int:
    """With the capability off every route is a plain 404, platform staff included."""
    return 404


@pytest.fixture
def capability_off():
    """The community resolver: ``organizations`` is False, as in this build."""
    reset_capability_resolver()
    yield


ALL_OFF_ROUTES = [route for routes in ROUTERS_OFF.values() for route in routes]
assert len(ALL_OFF_ROUTES) == 14


@pytest.mark.parametrize(("method", "template"), ALL_OFF_ROUTES)
@pytest.mark.parametrize("who", ["user", "admin", "super_admin"])
def test_with_the_capability_off_every_route_is_404(
    method,
    template,
    who,
    capability_off,
    client,
    user_token_headers,
    admin_token_headers,
    super_admin_token_headers,
):
    headers = {
        "user": user_token_headers,
        "admin": admin_token_headers,
        "super_admin": super_admin_token_headers,
    }[who]
    response = getattr(client, method)(
        template.format(g=uuid_pkg.uuid4()), headers=headers, **_body(method)
    )
    expected = _off_status(template=template)
    assert response.status_code == expected, (method, template, response.text)


@pytest.mark.parametrize(("method", "template"), ALL_OFF_ROUTES)
@pytest.mark.parametrize("who", ["user", "org_admin", "super_admin"])
def test_the_capability_off_404_holds_even_once_organization_rows_exist(
    method, template, who, support_world
):
    """Organization rows (a database that once served a tenant) must not switch the surface on."""
    w = support_world
    grant = w.request()
    reset_capability_resolver()
    headers = {
        "user": w.owner_headers,
        "org_admin": w.org_admin_headers,
        "super_admin": w.super_headers,
    }[who]
    response = getattr(w.client, method)(
        template.format(g=grant["uuid"]), headers=headers, **_body(method)
    )
    expected = _off_status(template=template)
    assert response.status_code == expected, (method, template, response.text)


def test_a_grant_header_is_refused_when_the_capability_is_off(support_world):
    """An active grant is not honoured once ``organizations`` is off: 400, never a bypass."""
    w = support_world
    grant_uuid = w.active_grant()
    ok = w.client.get(f"/api/files/{w.file.uuid}", headers=w.with_grant(grant_uuid))
    assert ok.status_code == 200, ok.text
    reset_capability_resolver()
    response = w.client.get(f"/api/files/{w.file.uuid}", headers=w.with_grant(grant_uuid))
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["code"] == "support_access_unavailable"
