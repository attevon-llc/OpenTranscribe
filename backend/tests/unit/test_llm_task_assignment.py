"""Per-task LLM connection assignment (v0.10.0, plan section 7.1). Needs Postgres.

The resolver is ``LLMService._resolve_user_llm_settings(db, user_id, task)``. Order: the
connection assigned to the task, else the user's active (default) one, else the system provider;
a connection that applies but cannot be used raises and never falls through. Every case runs
against real rows, so the foreign keys (cascade on delete) and the tenant predicate are the ones
production uses.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.enums import LLMTask
from app.models.llm_task_assignment import LLMTaskAssignment
from app.models.prompt import UserSetting
from app.models.user_llm_settings import UserLLMSettings
from app.services.llm import llm_task_queries as queries
from app.services.llm.llm_service import LLMConfigFailure
from app.services.llm.llm_service import LLMConfigurationError
from app.services.llm.llm_service import LLMService
from tests.fixtures.tag_world import join
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


class _NoCloseSession:
    """The fixture session with close() neutered: the factory closes the session it opens."""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def close(self) -> None:
        pass


def _config(db, owner, *, name=None, shared=False, **over) -> UserLLMSettings:
    row = UserLLMSettings(
        user_id=owner.id,
        name=name or f"cfg-{uuid.uuid4().hex[:6]}",
        provider=over.pop("provider", "ollama"),
        model_name=over.pop("model_name", "llama3"),
        base_url=over.pop("base_url", "http://ollama:11434/v1"),
        max_tokens=8192,
        temperature="0.3",
        is_shared=shared,
        **over,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _default(db, user, config) -> None:
    db.add(
        UserSetting(
            user_id=user.id, setting_key="active_llm_config_id", setting_value=str(config.id)
        )
    )
    db.commit()


@pytest.fixture
def user(db_session):
    return make_user(db_session, "task")


def _resolved_id(db, user, task):
    resolved = LLMService._resolve_user_llm_settings(db, user.id, task)
    return None if resolved is None else resolved.settings.id


def test_the_assigned_connection_beats_the_default_for_that_task_only(db_session, user):
    default = _config(db_session, user, model_name="default-model")
    chat = _config(db_session, user, model_name="chat-model")
    _default(db_session, user, default)
    queries.set_assignment(db_session, user.id, LLMTask.CHAT, chat.id)
    db_session.commit()

    assert _resolved_id(db_session, user, LLMTask.CHAT) == chat.id
    assert _resolved_id(db_session, user, LLMTask.SUMMARY) == default.id
    assert _resolved_id(db_session, user, None) == default.id, "no task asks for the default"


def test_a_task_assignment_works_without_any_default(db_session, user):
    only = _config(db_session, user)
    queries.set_assignment(db_session, user.id, LLMTask.TOPICS, only.id)
    db_session.commit()

    assert _resolved_id(db_session, user, LLMTask.TOPICS) == only.id
    assert _resolved_id(db_session, user, LLMTask.SUMMARY) is None, "system fallback applies"


def test_no_assignment_and_no_default_is_none_not_an_error(db_session, user):
    resolved = {
        task.value: LLMService._resolve_user_llm_settings(db_session, user.id, task)
        for task in LLMTask
    }
    assert set(resolved) == {
        "summary",
        "chat",
        "speaker_suggestions",
        "topics",
        "redaction_detection",
    }
    assert set(resolved.values()) == {None}


def test_reassigning_replaces_the_choice_in_one_row(db_session, user):
    first, second = _config(db_session, user), _config(db_session, user)
    queries.set_assignment(db_session, user.id, LLMTask.SUMMARY, first.id)
    queries.set_assignment(db_session, user.id, LLMTask.SUMMARY, second.id)
    db_session.commit()

    assert _resolved_id(db_session, user, LLMTask.SUMMARY) == second.id
    assert db_session.query(LLMTaskAssignment).filter_by(user_id=user.id).count() == 1


def test_deleting_the_connection_drops_the_assignment_and_the_default_applies(db_session, user):
    default, chat = _config(db_session, user), _config(db_session, user)
    _default(db_session, user, default)
    queries.set_assignment(db_session, user.id, LLMTask.CHAT, chat.id)
    db_session.commit()

    db_session.delete(chat)
    db_session.commit()

    assert db_session.query(LLMTaskAssignment).count() == 0, "no dangling pointer is possible"
    assert _resolved_id(db_session, user, LLMTask.CHAT) == default.id


def test_an_unusable_assigned_connection_raises_and_never_moves_to_the_default(db_session, user):
    default = _config(db_session, user)
    broken = _config(db_session, user, provider="nonesuch")
    _default(db_session, user, default)
    queries.set_assignment(db_session, user.id, LLMTask.SUMMARY, broken.id)
    db_session.commit()

    with pytest.raises(LLMConfigurationError) as caught:
        LLMService._resolve_user_llm_settings(db_session, user.id, LLMTask.SUMMARY)
    assert caught.value.reason is LLMConfigFailure.UNKNOWN_PROVIDER
    assert LLMService.describe_for_user(db_session, user.id, task=LLMTask.SUMMARY) is None
    assert LLMService.is_configured_for_user(db_session, user.id, task=LLMTask.SUMMARY) is False
    assert LLMService.is_configured_for_user(db_session, user.id, task=LLMTask.CHAT) is True


def test_an_assignment_to_another_tenants_shared_connection_is_refused(db_session):
    org_a, org_b = make_org(db_session, "A"), make_org(db_session, "B")
    owner, member, outsider = (make_user(db_session, n) for n in ("owner", "member", "outsider"))
    join(db_session, org_a, owner)
    join(db_session, org_a, member)
    join(db_session, org_b, outsider)
    shared = _config(db_session, owner, shared=True)
    queries.set_assignment(db_session, member.id, LLMTask.CHAT, shared.id)
    queries.set_assignment(db_session, outsider.id, LLMTask.CHAT, shared.id)
    db_session.commit()

    assert _resolved_id(db_session, member, LLMTask.CHAT) == shared.id
    with pytest.raises(LLMConfigurationError) as caught:
        LLMService._resolve_user_llm_settings(db_session, outsider.id, LLMTask.CHAT)
    assert caught.value.reason is LLMConfigFailure.NOT_FOUND


def test_stopping_the_share_clears_the_other_users_assignments_only(db_session):
    org = make_org(db_session, "S")
    owner, member = make_user(db_session, "owner"), make_user(db_session, "member")
    join(db_session, org, owner)
    join(db_session, org, member)
    shared = _config(db_session, owner, shared=True)
    queries.set_assignment(db_session, owner.id, LLMTask.CHAT, shared.id)
    queries.set_assignment(db_session, member.id, LLMTask.CHAT, shared.id)
    db_session.commit()

    queries.clear_assignments_of_others(db_session, shared.id, owner_id=owner.id)
    db_session.commit()

    assert queries.list_assignments(db_session, owner.id) == {"chat": shared.uuid}
    assert queries.list_assignments(db_session, member.id) == {}


def test_listing_and_task_chips_are_one_query_each_and_per_user(db_session, user):
    a, b = _config(db_session, user), _config(db_session, user)
    queries.set_assignment(db_session, user.id, LLMTask.CHAT, a.id)
    queries.set_assignment(db_session, user.id, LLMTask.TOPICS, a.id)
    queries.set_assignment(db_session, user.id, LLMTask.SUMMARY, b.id)
    db_session.commit()

    assert queries.list_assignments(db_session, user.id) == {
        "chat": a.uuid,
        "topics": a.uuid,
        "summary": b.uuid,
    }
    assert queries.tasks_using_configs(db_session, user.id, [a.id, b.id]) == {
        a.id: ["chat", "topics"],
        b.id: ["summary"],
    }
    assert queries.tasks_using_configs(db_session, user.id, []) == {}
    queries.clear_assignment(db_session, user.id, LLMTask.CHAT)
    assert queries.find_assigned_config_id(db_session, user.id, LLMTask.CHAT) is None


def test_the_service_built_for_a_task_carries_its_connection_key(monkeypatch, db_session, user):
    default = _config(db_session, user, model_name="default-model")
    chat = _config(db_session, user, model_name="chat-model")
    _default(db_session, user, default)
    queries.set_assignment(db_session, user.id, LLMTask.CHAT, chat.id)
    db_session.commit()
    monkeypatch.setattr("app.db.base.SessionLocal", lambda: _NoCloseSession(db_session))

    for_chat = LLMService.create_from_settings(user_id=user.id, task=LLMTask.CHAT)
    for_summary = LLMService.create_from_settings(user_id=user.id, task=LLMTask.SUMMARY)

    assert for_chat is not None and for_summary is not None
    assert (for_chat.config.model, for_chat.config.config_id) == ("chat-model", chat.id)
    assert (for_summary.config.model, for_summary.config.config_id) == (
        "default-model",
        default.id,
    )
    assert for_chat.budget_user_id == user.id


def test_the_system_provider_has_no_connection_key(monkeypatch, db_session, user):
    from app.core.config import settings

    monkeypatch.setattr(settings, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-system")
    monkeypatch.setattr(settings, "OPENAI_MODEL_NAME", "gpt-system")
    monkeypatch.setattr("app.db.base.SessionLocal", lambda: _NoCloseSession(db_session))

    service = LLMService.create_from_settings(user_id=user.id, task=LLMTask.SUMMARY)

    assert service is not None
    assert service.config.config_id is None


# ---------------------------------------------------------------------------
# A disabled connection is never resolved (v495, plan section 9.3): the assignment to it is
# skipped (the default answers), a disabled DEFAULT is refused rather than replaced by the
# system provider (it would move the user's transcripts unasked), and a conversation cannot pin it.
# ---------------------------------------------------------------------------


def test_an_assignment_to_a_disabled_connection_falls_back_to_the_default(db_session, user):
    default = _config(db_session, user)
    chat = _config(db_session, user, is_enabled=False)
    _default(db_session, user, default)
    queries.set_assignment(db_session, user.id, LLMTask.CHAT, chat.id)
    db_session.commit()

    assert _resolved_id(db_session, user, LLMTask.CHAT) == default.id
    assert queries.find_assigned_config_id(db_session, user.id, LLMTask.CHAT) is None


def test_enabling_it_again_restores_the_assignment(db_session, user):
    default = _config(db_session, user)
    chat = _config(db_session, user, is_enabled=False)
    _default(db_session, user, default)
    queries.set_assignment(db_session, user.id, LLMTask.CHAT, chat.id)
    db_session.commit()

    chat.is_enabled = True
    db_session.commit()

    assert _resolved_id(db_session, user, LLMTask.CHAT) == chat.id


def test_a_disabled_default_is_refused_and_never_replaced_by_the_system(db_session, user):
    default = _config(db_session, user, is_enabled=False)
    _default(db_session, user, default)

    with pytest.raises(LLMConfigurationError) as caught:
        LLMService._resolve_user_llm_settings(db_session, user.id, None)
    assert caught.value.reason is LLMConfigFailure.NOT_FOUND
    assert LLMService.is_configured_for_user(db_session, user.id) is False


def test_a_disabled_connection_assigned_without_a_default_means_the_system_applies(
    db_session, user
):
    only = _config(db_session, user, is_enabled=False)
    queries.set_assignment(db_session, user.id, LLMTask.TOPICS, only.id)
    db_session.commit()

    assert _resolved_id(db_session, user, LLMTask.TOPICS) is None


def test_a_conversation_cannot_pin_a_disabled_connection(db_session, user, monkeypatch):
    off = _config(db_session, user, is_enabled=False)
    monkeypatch.setattr("app.db.base.SessionLocal", lambda: _NoCloseSession(db_session))

    with pytest.raises(LLMConfigurationError) as caught:
        LLMService.create_from_config_id(user.id, off.id)
    assert caught.value.reason is LLMConfigFailure.NOT_FOUND


def test_an_enabled_connection_pin_still_builds(db_session, user, monkeypatch):
    on = _config(db_session, user)
    monkeypatch.setattr("app.db.base.SessionLocal", lambda: _NoCloseSession(db_session))

    service = LLMService.create_from_config_id(user.id, on.id)
    try:
        assert service.config.model == on.model_name
    finally:
        service.close()
