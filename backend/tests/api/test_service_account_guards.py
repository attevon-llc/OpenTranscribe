"""A service account can never become a person, over HTTP (issue #1393, design section 9).

Needs Postgres (wave run). The light half is ``tests/unit/auth/test_service_account_guards_unit.py``.
The service account here is inserted directly in the shape the ``ck_user_service_account_shape``
CHECK requires, so these tests do not depend on the admin API they sit beside.
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest

from app.core.auth_types import AUTH_TYPE_SERVICE
from app.core.auth_types import EXTERNAL_AUTH_NO_PASSWORD
from app.models.user import User

_NOT_EDITABLE = "service_account_not_editable"


@pytest.fixture
def service_account(db_session) -> User:
    hex_id = uuid_pkg.uuid4().hex
    account = User(
        email=f"service-{hex_id}@service-account.invalid",
        full_name=f"svc-guard-{hex_id[:8]}",
        hashed_password=EXTERNAL_AUTH_NO_PASSWORD,
        auth_type=AUTH_TYPE_SERVICE,
        role="user",
        is_superuser=False,
        is_active=True,
        approval_status="approved",
    )
    db_session.add(account)
    db_session.commit()
    db_session.refresh(account)
    return account


def _code(response) -> str:
    return str(response.json()["detail"]["code"])


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        (
            "put",
            "/api/admin/users/{u}/link-identity",
            {"json": {"provider": "oidc", "identifier": "sub-1"}},
        ),
        ("put", "/api/admin/users/{u}/external-email", {"json": {"email": "x@example.com"}}),
        ("post", "/api/admin/users/{u}/mfa/reset", {}),
        (
            "post",
            "/api/admin/users/{u}/reset-password",
            {"json": {"new_password": "Long-enough-Passw0rd!"}},
        ),
        ("put", "/api/admin/users/{u}/role", {"params": {"new_role": "admin"}}),
        ("put", "/api/users/{u}", {"json": {"role": "admin"}}),
        ("put", "/api/users/{u}", {"json": {"auth_type": "local"}}),
    ],
)
def test_identity_and_privilege_edits_are_refused(
    client, super_admin_token_headers, service_account, method, path, kwargs
):
    response = getattr(client, method)(
        path.format(u=service_account.uuid), headers=super_admin_token_headers, **kwargs
    )
    assert response.status_code == 409, response.text
    assert _code(response) == _NOT_EDITABLE


def test_the_label_and_active_flag_stay_editable(
    client, super_admin_token_headers, service_account
):
    response = client.put(
        f"/api/users/{service_account.uuid}",
        headers=super_admin_token_headers,
        json={"full_name": "renamed integration", "is_active": False},
    )
    assert response.status_code == 200, response.text
    assert response.json()["full_name"] == "renamed integration"
    assert response.json()["is_active"] is False


def test_a_service_account_is_not_a_share_or_group_target(
    client, user_token_headers, service_account
):
    collection = client.post(
        "/api/collections", headers=user_token_headers, json={"name": f"c-{uuid_pkg.uuid4()}"}
    )
    assert collection.status_code == 200, collection.text
    share = client.post(
        f"/api/collections/{collection.json()['uuid']}/shares",
        headers=user_token_headers,
        json={"target_type": "user", "target_uuid": str(service_account.uuid)},
    )
    assert share.status_code == 409, share.text
    assert _code(share) == _NOT_EDITABLE

    group = client.post(
        "/api/groups", headers=user_token_headers, json={"name": f"g-{uuid_pkg.uuid4()}"}
    )
    assert group.status_code == 201, group.text
    member = client.post(
        f"/api/groups/{group.json()['uuid']}/members",
        headers=user_token_headers,
        json={"user_uuid": str(service_account.uuid)},
    )
    assert member.status_code == 409, member.text


def test_directory_search_never_offers_a_service_account(
    client, user_token_headers, service_account
):
    response = client.get(
        "/api/users/search", headers=user_token_headers, params={"q": service_account.full_name}
    )
    assert response.status_code == 200, response.text
    assert str(service_account.uuid) not in response.text


def test_scim_cannot_see_a_service_account(client, db_session, service_account):
    from app.services.scim import scim_token_service

    _row, plaintext = scim_token_service.issue_token(db_session, name="guard", created_by=None)
    headers = {"Authorization": f"Bearer {plaintext}"}
    one = client.get(f"/scim/v2/Users/{service_account.uuid}", headers=headers)
    assert one.status_code == 404
    listed = client.get(
        "/scim/v2/Users",
        headers=headers,
        params={"filter": f'userName eq "{service_account.email}"'},
    )
    assert listed.status_code == 200
    assert listed.json()["totalResults"] == 0


def test_a_share_row_inserted_directly_still_grants_nothing(
    client, db_session, normal_user, service_account
):
    """Defense in depth: the owner-only rule in get_file_by_uuid_with_permission (mutation 6)."""
    from app.models.media import MediaFile
    from app.services.access.uuid_helpers import get_file_by_uuid_with_permission

    media = MediaFile(
        filename="e2e-svc-guard.wav",
        user_id=normal_user.id,
        storage_path="none",
        file_size=1,
        content_type="audio/wav",
        status="completed",
        is_public=True,
    )
    db_session.add(media)
    db_session.commit()
    from app.core.exceptions import ResourceNotFoundError

    with pytest.raises(ResourceNotFoundError):
        get_file_by_uuid_with_permission(
            db_session, media.uuid, service_account.id, allow_public=True
        )
    assert get_file_by_uuid_with_permission(db_session, media.uuid, normal_user.id) is media
