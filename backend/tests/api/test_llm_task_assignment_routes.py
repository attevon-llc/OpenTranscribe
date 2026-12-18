"""``/api/llm-settings/task-assignments`` and the derived card fields (plan sections 7, 9.4-9.7, 15).

Needs Postgres. Requests run as a real user in a real tenant, so the visibility rule (own, or
shared inside the tenant), the 404 for everything else and the local-only rule for redaction
detection are the production ones.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from decimal import Decimal

import pytest

from app.core.enums import LLMTask
from app.models.usage_event import UsageEvent
from app.models.user_llm_settings import UserLLMSettings
from app.services.llm import llm_task_queries
from tests.fixtures.tag_world import join
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

TASKS = "/api/llm-settings/task-assignments"
LOCAL_URL = "http://ollama:11434/v1"


@contextmanager
def _acting_as(user, org_id):
    from app.api.deps_context import get_current_context
    from app.api.endpoints.auth import get_current_active_user
    from app.main import app
    from app.services.access.request_context import RequestContext

    app.dependency_overrides[get_current_active_user] = lambda: user
    app.dependency_overrides[get_current_context] = lambda: RequestContext(
        user=user, org_id=org_id, org_role="org:member" if org_id is not None else None
    )
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_current_active_user, None)
        app.dependency_overrides.pop(get_current_context, None)


def _config(db, owner, *, provider="ollama", base_url=LOCAL_URL, shared=False, **over):
    row = UserLLMSettings(
        user_id=owner.id,
        name=f"cfg-{uuid.uuid4().hex[:6]}",
        provider=provider,
        model_name=over.pop("model_name", "m"),
        base_url=base_url,
        max_tokens=8192,
        temperature="0.3",
        is_shared=shared,
        **over,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def user(db_session):
    return make_user(db_session, "routes")


def _by_task(response) -> dict[str, dict]:
    assert response.status_code == 200, response.text
    return {row["task"]: row for row in response.json()["assignments"]}


def test_the_list_names_every_task_and_the_effective_connection(client, db_session, user):
    default = _config(db_session, user)
    chat = _config(db_session, user, provider="openai", base_url="https://api.openai.com/v1")
    from app.models.prompt import UserSetting

    db_session.add(
        UserSetting(
            user_id=user.id, setting_key="active_llm_config_id", setting_value=str(default.id)
        )
    )
    llm_task_queries.set_assignment(db_session, user.id, LLMTask.CHAT, chat.id)
    db_session.commit()

    with _acting_as(user, None):
        rows = _by_task(client.get(TASKS))

    assert set(rows) == {t.value for t in LLMTask}
    assert rows["chat"]["llm_config_uuid"] == str(chat.uuid)
    assert rows["chat"]["effective_config_uuid"] == str(chat.uuid)
    assert rows["chat"]["effective_egress"] == "remote"
    assert rows["summary"]["llm_config_uuid"] is None
    assert rows["summary"]["effective_config_uuid"] == str(default.uuid)
    assert rows["summary"]["effective_egress"] == "local"
    assert {r["effective_status"] for r in rows.values()} == {"ok"}


def test_nothing_configured_reads_none_not_an_error(client, db_session, user):
    with _acting_as(user, None):
        rows = _by_task(client.get(TASKS))
    assert {r["effective_status"] for r in rows.values()} == {"none"}


def test_put_assigns_replaces_and_clears(client, db_session, user):
    first, second = _config(db_session, user), _config(db_session, user)
    with _acting_as(user, None):
        put = client.put(f"{TASKS}/summary", json={"llm_config_uuid": str(first.uuid)})
        assert put.status_code == 200, put.text
        assert put.json()["effective_config_uuid"] == str(first.uuid)
        client.put(f"{TASKS}/summary", json={"llm_config_uuid": str(second.uuid)})
        assert _by_task(client.get(TASKS))["summary"]["llm_config_uuid"] == str(second.uuid)
        cleared = client.put(f"{TASKS}/summary", json={"llm_config_uuid": None})
        assert cleared.status_code == 200
        assert _by_task(client.get(TASKS))["summary"]["llm_config_uuid"] is None


def test_an_unknown_task_is_a_422_and_a_missing_connection_a_404(client, db_session, user):
    with _acting_as(user, None):
        assert client.put(f"{TASKS}/made_up", json={"llm_config_uuid": None}).status_code == 422
        missing = client.put(f"{TASKS}/chat", json={"llm_config_uuid": str(uuid.uuid4())})
        assert missing.status_code == 404


def test_someone_elses_private_or_other_tenant_connection_is_a_404(client, db_session):
    org_a, org_b = make_org(db_session, "A"), make_org(db_session, "B")
    owner, same, other = (make_user(db_session, n) for n in ("owner", "same", "other"))
    join(db_session, org_a, owner)
    join(db_session, org_a, same)
    join(db_session, org_b, other)
    private = _config(db_session, owner)
    shared = _config(db_session, owner, shared=True)
    body = {"llm_config_uuid": str(shared.uuid)}

    with _acting_as(same, org_a.id):
        assert client.put(f"{TASKS}/chat", json=body).status_code == 200
        hidden = client.put(f"{TASKS}/chat", json={"llm_config_uuid": str(private.uuid)})
        assert hidden.status_code == 404
    with _acting_as(other, org_b.id):
        assert client.put(f"{TASKS}/chat", json=body).status_code == 404


def test_redaction_detection_takes_only_a_local_connection(client, db_session, user):
    remote = _config(db_session, user, provider="openai", base_url="https://api.openai.com/v1")
    # A "local" provider name pointed at a public host is still remote.
    hosted = _config(db_session, user, provider="vllm", base_url="https://vllm.example.com/v1")
    local = _config(db_session, user)
    with _acting_as(user, None):
        for refused in (remote, hosted):
            response = client.put(
                f"{TASKS}/redaction_detection", json={"llm_config_uuid": str(refused.uuid)}
            )
            assert response.status_code == 422, response.text
        accepted = client.put(
            f"{TASKS}/redaction_detection", json={"llm_config_uuid": str(local.uuid)}
        )
        assert accepted.status_code == 200
        assert accepted.json()["effective_egress"] == "local"
        # The same remote connection is fine for a task that is not a detector.
        assert (
            client.put(f"{TASKS}/chat", json={"llm_config_uuid": str(remote.uuid)}).status_code
            == 200
        )


def test_unsharing_clears_the_other_members_assignments(client, db_session):
    org = make_org(db_session, "U")
    owner, member = make_user(db_session, "owner"), make_user(db_session, "member")
    join(db_session, org, owner)
    join(db_session, org, member)
    shared = _config(db_session, owner, shared=True)
    llm_task_queries.set_assignment(db_session, member.id, LLMTask.TOPICS, shared.id)
    llm_task_queries.set_assignment(db_session, owner.id, LLMTask.TOPICS, shared.id)
    db_session.commit()

    with _acting_as(owner, org.id):
        response = client.put(f"/api/llm-settings/config/{shared.uuid}", json={"is_shared": False})
        assert response.status_code == 200, response.text
        assert _by_task(client.get(TASKS))["topics"]["llm_config_uuid"] == str(shared.uuid)
    with _acting_as(member, org.id):
        assert _by_task(client.get(TASKS))["topics"]["llm_config_uuid"] is None


def test_the_connection_list_carries_egress_health_tasks_and_the_viewers_usage(
    client, db_session, user
):
    local = _config(db_session, user)
    remote = _config(
        db_session,
        user,
        provider="openai",
        base_url="https://api.openai.com/v1",
        last_error_at=datetime.now(UTC),
        last_error_code="auth_failed",
    )
    llm_task_queries.set_assignment(db_session, user.id, LLMTask.CHAT, remote.id)
    other = make_user(db_session, "other")
    for owner_id, config_id, tokens in ((user.id, local.id, 700), (other.id, local.id, 9_000)):
        db_session.add(
            UsageEvent(
                event_type="summary.tokens",
                quantity=Decimal(tokens),
                unit="tokens",
                user_id=owner_id,
                llm_config_id=config_id,
                event_metadata={
                    "provider": "ollama",
                    "model": "m",
                    "local": True,
                    "prompt_tokens": tokens,
                    "completion_tokens": 0,
                },
                created_at=datetime.now(UTC) - timedelta(days=2),
            )
        )
    db_session.add(
        UsageEvent(
            event_type="summary.tokens",
            quantity=Decimal(5_000),
            unit="tokens",
            user_id=user.id,
            llm_config_id=local.id,
            event_metadata={"provider": "ollama", "model": "m", "local": True},
            created_at=datetime.now(UTC) - timedelta(days=45),
        )
    )
    db_session.commit()

    with _acting_as(user, None):
        response = client.get("/api/llm-settings")
    assert response.status_code == 200, response.text
    cards = {c["uuid"]: c for c in response.json()["configurations"]}
    assert cards[str(local.uuid)]["egress"] == "local"
    assert cards[str(remote.uuid)]["egress"] == "remote"
    assert cards[str(remote.uuid)]["tasks"] == ["chat"]
    assert cards[str(local.uuid)]["tasks"] == []
    assert cards[str(remote.uuid)]["health"]["state"] == "error"
    assert cards[str(remote.uuid)]["health"]["last_error_code"] == "auth_failed"
    assert cards[str(local.uuid)]["health"]["state"] == "never_used"
    # Only the viewer's own events, only the last 30 days; a local model is free, so $0.
    assert cards[str(local.uuid)]["usage_30d"] == {"tokens": 700, "estimated_cost_usd": 0.0}
    assert cards[str(remote.uuid)]["usage_30d"] == {"tokens": 0, "estimated_cost_usd": None}
