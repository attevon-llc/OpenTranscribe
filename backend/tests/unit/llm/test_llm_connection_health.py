"""Passive connection health and per-connection usage, recorded at the metering seam (plan 7.2, 7.3).

The classification tests need no database. The rest run the real ``LLMService.chat_completion`` /
``chat_completion_stream`` with only the provider call replaced, against Postgres, so the stamps
and the usage events are the ones production writes.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import httpx
import pytest
import requests
from sqlalchemy.orm import Session

from app.core.enums import LLMErrorCode
from app.core.exceptions import LLMResponseError
from app.core.exceptions import LLMUnavailableError
from app.models.usage_event import UsageEvent
from app.models.user_llm_settings import UserLLMSettings
from app.services.llm import llm_connection_health as health
from app.services.llm import llm_usage
from app.services.llm.llm_budget import LLMBudgetExceededError
from app.services.llm.llm_service import LLMEndpointBlockedError
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_stream import LLMStreamEvent
from app.services.llm.llm_types import LLMConfig
from app.services.llm.llm_types import LLMProvider
from app.services.llm.llm_types import LLMResponse
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


class _NoCloseSession:
    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def close(self) -> None:
        pass


# --- classification: a class of failure, never text ---------------------------------------- #


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, LLMErrorCode.AUTH_FAILED),
        (403, LLMErrorCode.AUTH_FAILED),
        (404, LLMErrorCode.MODEL_NOT_FOUND),
        (402, LLMErrorCode.QUOTA_EXCEEDED),
        (429, LLMErrorCode.RATE_LIMITED),
        (408, LLMErrorCode.TIMEOUT),
        (504, LLMErrorCode.TIMEOUT),
        (500, LLMErrorCode.PROVIDER_ERROR),
        (503, LLMErrorCode.PROVIDER_ERROR),
        (None, LLMErrorCode.PROVIDER_ERROR),
    ],
)
def test_an_http_status_maps_to_a_closed_code(status, code):
    assert health.code_for_status(status) is code


def test_exceptions_map_by_type_and_cause_never_by_message():
    timeout = LLMUnavailableError("Request timed out after 300 seconds")
    timeout.__cause__ = requests.exceptions.ReadTimeout("secret prompt text")
    cases = {
        LLMErrorCode.AUTH_FAILED: LLMResponseError("LLM API error: HTTP 401", http_status=401),
        LLMErrorCode.RATE_LIMITED: LLMResponseError("anything", http_status=429),
        LLMErrorCode.TIMEOUT: timeout,
        LLMErrorCode.BUDGET_REFUSED: LLMBudgetExceededError("llm_budget_exceeded"),
        LLMErrorCode.EGRESS_REFUSED: LLMEndpointBlockedError("private address"),
        LLMErrorCode.PROVIDER_ERROR: LLMResponseError("Empty content in LLM response"),
    }
    assert {health.code_for_exception(exc) for exc in cases.values()} == set(cases)
    for code, exc in cases.items():
        assert health.code_for_exception(exc) is code


def test_a_stream_error_event_maps_the_same_way():
    cases = [
        (LLMStreamEvent(type="error", http_status=401), LLMErrorCode.AUTH_FAILED),
        (LLMStreamEvent(type="error", http_status=429), LLMErrorCode.RATE_LIMITED),
        (LLMStreamEvent(type="error", timed_out=True), LLMErrorCode.TIMEOUT),
        (LLMStreamEvent(type="error", code="llm_budget_exceeded"), LLMErrorCode.BUDGET_REFUSED),
        (LLMStreamEvent(type="error", code="llm_endpoint_blocked"), LLMErrorCode.EGRESS_REFUSED),
        (LLMStreamEvent(type="error", message="Connection error: X"), LLMErrorCode.PROVIDER_ERROR),
    ]
    for event, code in cases:
        assert health.code_for_stream_error(event) is code


def test_the_card_state_follows_the_newest_signal():
    now = datetime.now(UTC)
    later = now + timedelta(seconds=5)
    assert health.health_of(None, None, None).state == "never_used"
    assert health.health_of(now, None, None).state == "healthy"
    assert health.health_of(None, now, "timeout").state == "error"
    assert health.health_of(now, later, "timeout").state == "error"
    assert health.health_of(later, now, "timeout").state == "healthy"


# --- recording ------------------------------------------------------------------------------ #


@pytest.fixture(autouse=True)
def _fresh_throttle():
    health._last_write.clear()
    yield
    health._last_write.clear()


@pytest.fixture
def connection(monkeypatch, db_session):
    monkeypatch.setattr("app.db.session_utils.SessionLocal", lambda: _NoCloseSession(db_session))
    monkeypatch.setattr("app.db.base.SessionLocal", lambda: _NoCloseSession(db_session))
    user = make_user(db_session, "health")
    row = UserLLMSettings(
        user_id=user.id,
        name=f"health-{uuid.uuid4().hex[:6]}",
        provider="custom",
        model_name="m",
        base_url="http://mock-llm:5199/v1",
        max_tokens=8192,
        temperature="0.3",
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return user, row


def _row(db: Session, config: UserLLMSettings) -> UserLLMSettings:
    db.expire_all()
    row = db.get(UserLLMSettings, config.id)
    assert row is not None
    return row


def test_a_success_stamps_last_used_and_never_touches_updated_at(db_session, connection):
    _, config = connection
    edited_at = config.updated_at
    health.record_outcome(config.id)
    row = _row(db_session, config)
    assert row.last_used_at is not None
    assert row.last_error_code is None
    assert row.updated_at == edited_at, "health is not an edit of the connection"


def test_a_failure_stamps_only_the_class_of_failure(db_session, connection):
    _, config = connection
    health.record_outcome(config.id, LLMErrorCode.AUTH_FAILED)
    row = _row(db_session, config)
    assert (row.last_error_code, row.last_used_at) == ("auth_failed", None)
    assert row.last_error_at is not None


def test_writes_are_throttled_in_the_process_and_in_the_database(db_session, connection):
    _, config = connection
    health.record_outcome(config.id)
    first = _row(db_session, config).last_used_at
    health.record_outcome(config.id)  # skipped in this process
    health._last_write.clear()
    health.record_outcome(config.id)  # reaches the database; its conditional UPDATE refuses
    assert _row(db_session, config).last_used_at == first


def test_a_success_after_a_failure_is_always_recorded(db_session, connection):
    _, config = connection
    health.record_outcome(config.id)
    health.record_outcome(config.id, LLMErrorCode.TIMEOUT)
    assert health.health_of(*_stamps(db_session, config)).state == "error"
    health.record_outcome(config.id)
    assert health.health_of(*_stamps(db_session, config)).state == "healthy"


def _stamps(db, config):
    row = _row(db, config)
    return row.last_used_at, row.last_error_at, row.last_error_code


def _row_stamps_unchanged(db, config) -> bool:
    return bool(_stamps(db, config) == (None, None, None))


def test_the_system_provider_and_a_database_fault_are_ignored(monkeypatch, db_session, connection):
    health.record_outcome(None)  # no stored connection: nothing to stamp
    _, config = connection

    def broken():
        raise RuntimeError("database down")

    monkeypatch.setattr("app.db.session_utils.SessionLocal", broken)
    health.record_outcome(config.id)  # logged, never raised
    assert _row_stamps_unchanged(db_session, config)


# --- through the real metering seam -------------------------------------------------------- #


def _service(config: UserLLMSettings, user) -> LLMService:
    service = LLMService(
        LLMConfig(
            provider=LLMProvider.CUSTOM,
            model="m",
            base_url="http://mock-llm:5199/v1",
            api_key="k",
            config_id=config.id,
        )
    )
    service.budget_user_id = user.id
    return service


def test_a_feature_call_stamps_health_and_attributes_its_usage_to_the_connection(
    monkeypatch, db_session, connection
):
    user, config = connection
    service = _service(config, user)
    monkeypatch.setattr(
        service,
        "_chat_completion_untracked",
        lambda messages, call, **kw: LLMResponse(content="an answer"),
    )

    service.chat_completion([{"role": "user", "content": "hello"}])

    assert _row(db_session, config).last_used_at is not None
    event = db_session.query(UsageEvent).filter(UsageEvent.llm_config_id == config.id).one()
    assert (event.event_type, event.user_id) == ("chat.prep.tokens", user.id)


def test_a_failed_call_records_the_class_and_still_raises(monkeypatch, db_session, connection):
    user, config = connection
    service = _service(config, user)

    def refuse(messages, call, **kw):
        raise LLMResponseError("LLM API error: HTTP 401", http_status=401)

    monkeypatch.setattr(service, "_chat_completion_untracked", refuse)

    with pytest.raises(LLMResponseError):
        service.chat_completion([{"role": "user", "content": "hello"}])

    row = _row(db_session, config)
    assert (row.last_error_code, row.last_used_at) == ("auth_failed", None)


def test_the_connection_test_and_benchmarks_do_not_stamp_health(
    monkeypatch, db_session, connection
):
    user, config = connection
    service = _service(config, user)
    monkeypatch.setattr(
        service, "_chat_completion_untracked", lambda m, c, **kw: LLMResponse(content="ok")
    )

    service.chat_completion([{"role": "user", "content": "x"}], enforce_budget=False)

    assert _row(db_session, config).last_used_at is None


def test_a_task_run_folds_the_connection_into_its_single_usage_event(
    monkeypatch, db_session, connection
):
    user, config = connection
    service = _service(config, user)
    monkeypatch.setattr(
        service, "_chat_completion_untracked", lambda m, c, **kw: LLMResponse(content="ok")
    )

    with llm_usage.llm_usage_run("summary", file_id=None):
        service.chat_completion([{"role": "user", "content": "x"}])
        service.chat_completion([{"role": "user", "content": "y"}])

    events = db_session.query(UsageEvent).filter(UsageEvent.llm_config_id == config.id).all()
    assert [e.event_type for e in events] == ["summary.tokens"]


def test_a_connection_deleted_while_the_call_ran_detaches_the_event_instead_of_losing_it(
    db_session,
):
    from app.services.llm.usage_service import record_event

    recorded = record_event(
        db_session,
        event_type="summary.tokens",
        quantity=10,
        unit="tokens",
        llm_config_id=2_000_000_000,
        idempotency_key=f"detach-{uuid.uuid4().hex}",
    )
    assert recorded is True
    event = db_session.query(UsageEvent).order_by(UsageEvent.created_at.desc()).first()
    assert event is not None and event.llm_config_id is None


def test_a_finished_stream_stamps_health_and_an_abandoned_one_does_not(
    monkeypatch, db_session, connection
):
    user, config = connection
    service = _service(config, user)

    def stream(events):
        async def _stream(messages, cancel_event=None, **kw):
            for event in events:
                yield event

        return _stream

    async def drain(events, *, stop_after=None):
        monkeypatch.setattr(service, "_chat_completion_stream_untracked", stream(events))
        seen = 0
        agen = service.chat_completion_stream([{"role": "user", "content": "x"}])
        async for _ in agen:
            seen += 1
            if stop_after is not None and seen >= stop_after:
                break
        await agen.aclose()

    asyncio.run(
        drain(
            [LLMStreamEvent(type="delta", text="a"), LLMStreamEvent(type="delta", text="b")],
            stop_after=1,
        )
    )
    assert _row(db_session, config).last_used_at is None, "abandoned: says nothing"

    asyncio.run(drain([LLMStreamEvent(type="delta", text="a"), LLMStreamEvent(type="done")]))
    assert _row(db_session, config).last_used_at is not None

    asyncio.run(drain([LLMStreamEvent(type="error", http_status=429, transient=True)]))
    assert _row(db_session, config).last_error_code == "rate_limited"


@pytest.mark.parametrize(
    ("failure", "timed_out"),
    [(httpx.ConnectTimeout("t"), True), (httpx.ConnectError("refused"), False)],
)
def test_the_stream_opener_reports_a_timeout_apart_from_a_refused_connection(
    monkeypatch, failure, timed_out
):
    from app.services.llm import llm_http_stream

    def _refuse(request: httpx.Request) -> httpx.Response:
        raise failure

    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr(llm_http_stream, "_sleep", _no_sleep)

    async def _open() -> object:
        async with httpx.AsyncClient(transport=httpx.MockTransport(_refuse)) as client:
            request = client.build_request("POST", "http://mock-llm:5199/v1/chat/completions")
            return await llm_http_stream._open_stream(client, request, None)

    event = asyncio.run(_open())

    assert isinstance(event, LLMStreamEvent)
    assert event.timed_out is timed_out
    assert health.code_for_stream_error(event) is (
        LLMErrorCode.TIMEOUT if timed_out else LLMErrorCode.PROVIDER_ERROR
    )
