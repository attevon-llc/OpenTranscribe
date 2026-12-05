"""Real-cluster proof of tenant-safe did-you-mean and ACL-safe autocomplete (#1076 SQ-S).

Pending wave run (needs the live OpenSearch stack). Tenant B indexes "zyxtrolex"; tenant A
asks for "zyxtrolax" and must get no suggestion, tenant B must get "zyxtrolex". A title of a
file shared to A appears in A's autocomplete; an unshared one never does.
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest

from app.services.search.did_you_mean import get_did_you_mean
from app.services.search.suggestions import get_suggestions
from tests.fixtures.chunks_plane import point_chunks_plane
from tests.fixtures.opensearch_test_index import create_test_index
from tests.fixtures.opensearch_test_index import delete_test_index

pytestmark = pytest.mark.integration


@pytest.fixture
def chunks_index(monkeypatch):
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search import did_you_mean as dym
    from app.services.search import index_admin
    from app.services.search import space_routing
    from app.services.search import suggestions as sug

    client = get_opensearch_client()
    assert client is not None
    name = f"test_dym_{uuid_pkg.uuid4().hex[:10]}"
    try:
        create_test_index(client, name, index_admin._get_index_body_with_dimension(384))
        point_chunks_plane(monkeypatch, name, client=client)
        # Both tenants read the original family (no tenant row), so the handle's read alias
        # is the throwaway whatever spaces the stack's Postgres holds for orgs 1 and 2.
        monkeypatch.setattr(space_routing, "resolve_tenant_space", lambda _org: None)
        monkeypatch.setattr(dym, "_chunks_index_verified", lambda *_: True)
        monkeypatch.setattr(sug, "_chunks_index_verified", lambda *_: True)
        yield client, name
    finally:
        delete_test_index(client, name)


def _index(client, name, *, org, users, title, content):
    file_uuid = str(uuid_pkg.uuid4())
    client.index(
        index=name,
        id=f"{file_uuid}_0",
        refresh=True,
        body={
            "file_uuid": file_uuid,
            "chunk_index": 0,
            "title": title,
            "content": content,
            "organization_id": org,
            "accessible_user_ids": users,
            "speaker": "Speaker One",
        },
    )


def test_did_you_mean_never_crosses_tenants(chunks_index):
    client, name = chunks_index
    _index(client, name, org=2, users=[20], title="b meeting", content="the zyxtrolex plan")
    _index(client, name, org=1, users=[10], title="a meeting", content="ordinary budget talk")
    assert get_did_you_mean("zyxtrolax", user_id=10, organization_id=1) is None
    result = get_did_you_mean("zyxtrolax", user_id=20, organization_id=2)
    assert result is not None and result["text"] == "zyxtrolex"


def test_autocomplete_never_offers_an_unshared_title(chunks_index):
    client, name = chunks_index
    _index(client, name, org=1, users=[10, 11], title="Shared quarterly review", content="x")
    _index(client, name, org=1, users=[11], title="Private quarterly secrets", content="y")
    titles = [
        s["text"]
        for s in get_suggestions("quarterly", user_id=10, organization_id=1)
        if s["type"] == "title"
    ]
    assert titles == ["Shared quarterly review"]
