"""Did-you-mean never offers a term from a file the caller cannot read (#1076 SQ-S).

The stub cluster HONOURS the collate query it is sent: a candidate survives only if some
document passes the collate filter list, as a real cluster with ``prune: false`` behaves. With
collate removed from the body the stub offers every candidate, so the test fails (red proof).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy.orm import Session

from app.services.search import access_filter
from app.services.search import did_you_mean
from app.services.search.did_you_mean import get_did_you_mean
from tests.fixtures.opensearch_filter_eval import matches_all


class _Indices:
    def exists(self, index: str) -> bool:
        return True


class _Cluster:
    def __init__(self, docs: list[dict[str, Any]], candidates: list[str]) -> None:
        self.indices = _Indices()
        self.docs = docs
        self.candidates = candidates
        self.bodies: list[dict[str, Any]] = []
        self.acl_sessions: list[Any] = []

    def search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        self.bodies.append(body)
        collate = body["suggest"]["did_you_mean"]["phrase"].get("collate")
        options = []
        for cand in self.candidates:
            if collate is not None:
                flt = collate["query"]["source"]["bool"]["filter"]
                if not any(cand in d["content"].split() and matches_all(d, flt) for d in self.docs):
                    continue
            options.append({"text": cand, "highlighted": f"<em>{cand}</em>"})
        return {"suggest": {"did_you_mean": [{"options": options}]}}


def _doc(org: int, content: str) -> dict[str, Any]:
    return {
        "organization_id": org,
        "accessible_user_ids": [1] if org == 1 else [2],
        "content": content,
    }


@pytest.fixture
def cluster(monkeypatch):
    c = _Cluster(
        docs=[_doc(2, "the zyxtrolex project"), _doc(1, "an ordinary meeting")],
        candidates=["zyxtrolex"],
    )
    monkeypatch.setattr(did_you_mean._client, "opensearch_client", c)
    monkeypatch.setattr(did_you_mean, "_chunks_index_verified", lambda *_: True)

    # The ACL clause's organization-collection arm is a Postgres read; none here.
    def _acl(user_id: int, org: int | None, db: Any) -> dict[str, Any]:
        c.acl_sessions.append(db)
        return {"term": {"accessible_user_ids": user_id}}

    monkeypatch.setattr(access_filter, "_acl_clause", _acl)
    return c


def test_other_tenants_term_is_never_offered(cluster):
    assert get_did_you_mean("zyxtrolax", user_id=1, organization_id=1) is None


def test_the_owning_tenant_gets_the_correction(cluster):
    result = get_did_you_mean("zyxtrolax", user_id=2, organization_id=2)
    assert result == {"text": "zyxtrolex", "highlighted": "<em>zyxtrolex</em>"}


def test_body_carries_collate_with_scope_and_no_pruning(cluster):
    get_did_you_mean("zyxtrolax", user_id=1, organization_id=1)
    phrase = cluster.bodies[0]["suggest"]["did_you_mean"]["phrase"]
    assert phrase["field"] == "content.trigram"
    assert phrase["collate"]["prune"] is False
    flt = phrase["collate"]["query"]["source"]["bool"]["filter"]
    assert {"term": {"organization_id": 1}} in flt


def test_query_is_bounded(cluster):
    get_did_you_mean("x" * 5000, user_id=1, organization_id=1)
    assert len(cluster.bodies[0]["suggest"]["text"]) == 200


def test_same_text_is_not_a_correction(cluster):
    cluster.candidates = ["Zyxtrolex"]
    assert get_did_you_mean("zyxtrolex", user_id=2, organization_id=2) is None


def test_the_request_session_reaches_the_scope_filter(cluster):
    request_db = MagicMock(spec=Session)

    get_did_you_mean("zyxtrolax", user_id=1, organization_id=1, db=request_db)

    assert cluster.acl_sessions == [request_db]
