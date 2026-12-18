"""The counted tier leaves the caller's hidden files out of its counts (audit D10 follow-up).

The chunk and digest queries already exclude the hidden files of an unscoped turn. The counted
leg (``answer_aggregation``) did not: a "how many meetings mention X" answer drew on a file the
caller had hidden, in the Postgres occurrence count, the date-filtered file list and the
OpenSearch filters, and the fan-out docstring claimed every leg excluded them. The recurrence
leg takes no exclusion because it declines an unbounded scope, the only scope that has one.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

import pytest

from app.services.chat import fanout as chat_fanout
from app.services.chat import planner
from app.services.chat.aggregation import base_filters
from app.services.chat.aggregation_queries import _files_in_period
from app.services.chat.aggregation_queries import _occurrence_count
from app.services.chat.router import INTENT_AGGREGATE
from app.services.chat.router import TIER_AGGREGATE
from app.services.chat.router import Route
from app.services.chat.settings import ChatSettings
from app.services.search import chunk_retrieval
from tests.fixtures import state_resets
from tests.unit.chat.test_chat_permissions_aggregation import MARCH
from tests.unit.chat.test_chat_permissions_aggregation import _add_file
from tests.unit.chat.test_chat_permissions_aggregation import _add_segment

pytestmark = pytest.mark.unit

HIDDEN = ["11111111-1111-1111-1111-111111111111"]


def test_the_opensearch_filters_leave_the_hidden_files_out():
    filters = base_filters(
        user_id=7, organization_id=None, file_uuids=None, exclude_file_uuids=HIDDEN
    )

    assert {"bool": {"must_not": [{"terms": {"file_uuid": HIDDEN}}]}} in filters


@pytest.mark.parametrize("exclude", [None, []])
def test_nothing_to_exclude_adds_no_clause(exclude):
    plain = base_filters(user_id=7, organization_id=None, file_uuids=None)

    assert (
        base_filters(user_id=7, organization_id=None, file_uuids=None, exclude_file_uuids=exclude)
        == plain
    )


def test_the_occurrence_count_leaves_a_hidden_file_out(db_session, normal_user):
    shown = _add_file(db_session, normal_user, organization_id=None, title="Shown")
    _add_segment(db_session, shown, "the gizmo rollout")
    hidden = _add_file(db_session, normal_user, organization_id=None, title="Hidden")
    _add_segment(db_session, hidden, "gizmo gizmo gizmo")

    everything = _occurrence_count(db_session, "gizmo", normal_user.id, None, None)
    visible = _occurrence_count(db_session, "gizmo", normal_user.id, None, None, [str(hidden.uuid)])

    assert (everything, visible) == (4, 1)


def test_the_date_filtered_file_list_leaves_a_hidden_file_out(db_session, normal_user):
    import datetime as dt

    shown = _add_file(
        db_session,
        normal_user,
        organization_id=None,
        title="Shown",
        recorded=dt.datetime(2025, 3, 10, tzinfo=dt.UTC),
    )
    hidden = _add_file(
        db_session,
        normal_user,
        organization_id=None,
        title="Hidden",
        recorded=dt.datetime(2025, 3, 12, tzinfo=dt.UTC),
    )

    found = _files_in_period(db_session, MARCH, normal_user.id, None, None, [str(hidden.uuid)])

    assert found is not None
    assert found[0] == [str(shown.uuid)]


def test_the_counted_fanout_leg_is_handed_the_hidden_files(monkeypatch):
    """Red before: ``answer_aggregation`` was called with no exclusion at all."""
    from app.services.chat import aggregation_service

    state_resets.reset_chat_leg_executor()
    seen: list[Any] = []

    def fake_aggregation(question, route, **kwargs):
        seen.append(kwargs.get("exclude_file_uuids"))

    monkeypatch.setattr(aggregation_service, "answer_aggregation", fake_aggregation)
    monkeypatch.setattr(chunk_retrieval, "retrieve_chunks", lambda query, **kwargs: [])
    monkeypatch.setattr("app.services.opensearch_service.get_opensearch_client", lambda: None)
    monkeypatch.setattr(
        chat_fanout, "resolve", lambda organization_id: type("S", (), {"read_alias": "x"})()
    )

    chat_fanout._run_plan_fanout(
        plan=planner.Plan(wants=("counted",)),
        decision=Route(intent=INTENT_AGGREGATE, tiers=(TIER_AGGREGATE,)),
        effective_query="how many meetings mention gizmo",
        question="how many meetings mention gizmo",
        user_id=1,
        organization_id=None,
        file_uuids=None,
        speakers=None,
        settings=ChatSettings(rerank_enabled=False),
        search_mode="keyword",
        session_scope=lambda: nullcontext(),
        assistant_message_uuid="00000000-0000-0000-0000-000000000000",
        meta={},
        exclude_file_uuids=HIDDEN,
    )
    state_resets.reset_chat_leg_executor()

    assert seen == [HIDDEN]
