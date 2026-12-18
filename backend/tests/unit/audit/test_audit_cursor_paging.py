"""Audit-log keyset paging: cursor codec, query body, and a full walk across a timestamp tie."""

from __future__ import annotations

import base64
import json
from typing import Any

import pytest
from fastapi import status

from app.auth import audit_query
from app.auth.audit_cursor import InvalidAuditCursorError
from app.auth.audit_cursor import decode_cursor
from app.auth.audit_cursor import encode_cursor


def _b64(obj: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


def test_cursor_round_trips_and_is_url_safe():
    token = encode_cursor([1700000000000, "evt/+=id"])
    assert all(c.isalnum() or c in "-_" for c in token)
    assert decode_cursor(token) == [1700000000000, "evt/+=id"]


def test_cursor_after_a_legacy_event_carries_a_null_event_id():
    assert decode_cursor(encode_cursor([1700000000000, None])) == [1700000000000, None]


@pytest.mark.parametrize(
    "token",
    [
        "!!!not-base64!!!",
        _b64("a string"),
        _b64([1]),
        _b64([1, "a", "extra"]),
        _b64(["not-int", "id"]),
        _b64([True, "id"]),
        _b64([1, 5]),
        _b64([1, ""]),
        _b64([1, "x" * 200]),
        _b64({"a": 1}),
        base64.urlsafe_b64encode(b"\xff\xfe").decode(),
    ],
)
def test_malformed_cursor_is_rejected(token):
    with pytest.raises(InvalidAuditCursorError):
        decode_cursor(token)


class _PagingFake:
    """Honours ``sort`` (timestamp, _id; both desc), ``search_after`` and ``size``."""

    class _Indices:
        def exists(self, index):
            return True

    def __init__(self, docs: list[tuple[str, int]]):
        self.docs = docs  # (_id, epoch ms)
        self.indices = self._Indices()
        self.bodies: list[dict] = []

    def search(self, index, body):
        self.bodies.append(body)
        rows = sorted(self.docs, key=lambda d: (d[1], d[0]), reverse=True)
        after = body.get("search_after")
        if after is not None:
            rows = [r for r in rows if (r[1], r[0]) < (after[0], after[1])]
        rows = rows[: body["size"]]
        return {
            "hits": {
                "hits": [
                    {"_id": i, "_source": {"timestamp": t, "event_id": i}, "sort": [t, i]}
                    for i, t in rows
                ],
                "total": {"value": len(self.docs)},
            }
        }


@pytest.fixture
def fake(monkeypatch):
    # Seven events; e3/e4/e5 share one timestamp, which straddles the page boundary of 3.
    f = _PagingFake(
        [("e1", 100), ("e2", 200), ("e3", 300), ("e4", 300), ("e5", 300), ("e6", 400), ("e7", 500)]
    )
    monkeypatch.setattr(audit_query, "_build_audit_opensearch_client", lambda: f)
    monkeypatch.setattr(audit_query.settings, "AUDIT_LOG_TO_OPENSEARCH", True)
    return f


def test_query_body_uses_total_sort_and_no_offset(fake):
    audit_query.query_audit_logs(limit=3)
    body = fake.bodies[0]
    assert "from" not in body
    assert body["sort"] == [
        {"timestamp": {"order": "desc"}},
        {"event_id": {"order": "desc", "missing": "_last"}},
    ]
    assert all("_id" not in clause for clause in body["sort"])
    assert body["size"] == 4  # one extra row tells whether another page exists
    assert "search_after" not in body


def test_walk_returns_every_event_once_in_order_across_a_tie(fake):
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        result = audit_query.query_audit_logs(limit=3, cursor=cursor)
        seen += [log["id"] for log in result["logs"]]
        pages += 1
        cursor = result["next_cursor"]
        if cursor is None:
            break
        assert pages < 10
    assert seen == ["e7", "e6", "e5", "e4", "e3", "e2", "e1"]
    assert pages == 3


def test_exact_multiple_has_no_empty_last_page(fake):
    fake.docs = fake.docs[:6]
    first = audit_query.query_audit_logs(limit=3)
    second = audit_query.query_audit_logs(limit=3, cursor=first["next_cursor"])
    assert len(second["logs"]) == 3
    assert second["next_cursor"] is None


def test_route_rejects_a_crafted_cursor_with_422(client, super_admin_token_headers, fake):
    response = client.get(
        "/api/admin/audit-logs", params={"cursor": "garbage!!"}, headers=super_admin_token_headers
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY, response.text


def test_route_pages_by_cursor(client, super_admin_token_headers, fake):
    ids: list[str] = []
    cursor = None
    for _ in range(5):
        params: dict[str, Any] = {"limit": 3}
        if cursor:
            params["cursor"] = cursor
        response = client.get(
            "/api/admin/audit-logs", params=params, headers=super_admin_token_headers
        )
        assert response.status_code == status.HTTP_200_OK, response.text
        data = response.json()
        assert "offset" not in data
        ids += [log["id"] for log in data["logs"]]
        cursor = data["next_cursor"]
        if cursor is None:
            break
    assert ids == ["e7", "e6", "e5", "e4", "e3", "e2", "e1"]


def test_sink_writes_event_id_into_the_source_and_the_mapping_types_it(monkeypatch):
    from app.auth.audit_sink import AUDIT_PROPERTIES
    from app.auth.audit_sink import AuditSink
    from tests.unit.support.audit_bulk_fakes import FakeBulkOpenSearch

    assert AUDIT_PROPERTIES["event_id"] == {"type": "keyword"}
    fake = FakeBulkOpenSearch()
    sink = AuditSink()
    monkeypatch.setattr(sink, "_get_drain_client", lambda: fake)
    sink._bulk_create({"evt-1": {"timestamp": "2026-01-01T00:00:00+00:00"}})
    ((_, source),) = fake.docs.items()
    assert source["event_id"] == "evt-1"
