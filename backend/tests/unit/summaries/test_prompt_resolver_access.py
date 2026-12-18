"""The summary-prompt resolver applies the usable-by rule to an explicit ``prompt_uuid`` (plan 10.3).

``POST /files/{uuid}/summarize`` already refuses an unusable ``prompt_uuid`` (404). The worker
paths (collection default, retry, recovery, reprocess) hand the resolver a uuid with no request
in front of it, so the resolver is the last gate: a private prompt of another user must resolve
to the caller's own default, never to that prompt's text. The last-resort fallback must never
hand out an internal system prompt (``speaker_identification``) as a summary template.
"""

from __future__ import annotations

import pytest

from app.models.prompt import SummaryPrompt
from app.services.summaries.prompt_manager import get_system_default_prompt_record
from app.services.summaries.prompt_manager import resolve_active_prompt_record


def _prompt(db, owner, name, *, shared=False, active=True, system=False, content_type="general"):
    row = SummaryPrompt(
        name=name,
        prompt_text=f"text of {name}",
        is_system_default=system,
        user_id=None if system else owner.id,
        is_active=active,
        is_shared=shared,
        content_type=content_type,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _only_system_prompts(db, *content_types):
    """Leave exactly the system defaults of ``content_types`` active (rolled back with the test)."""
    db.query(SummaryPrompt).filter(SummaryPrompt.is_system_default.is_(True)).update(
        {"is_active": False}, synchronize_session=False
    )
    for content_type in content_types:
        row = (
            db.query(SummaryPrompt)
            .filter(
                SummaryPrompt.is_system_default.is_(True),
                SummaryPrompt.content_type == content_type,
            )
            .first()
        )
        if row is None:
            row = SummaryPrompt(
                name=f"system {content_type}",
                prompt_text="t",
                is_system_default=True,
                content_type=content_type,
            )
            db.add(row)
        row.is_active = True
    db.commit()
    db.expire_all()


def test_a_private_prompt_of_another_user_is_not_resolved(db_session, normal_user, other_user):
    theirs = _prompt(db_session, other_user, "private")

    resolved = resolve_active_prompt_record(normal_user.id, db_session, str(theirs.uuid))

    assert resolved is None or resolved.id != theirs.id


def test_an_unshared_prompt_is_not_resolved_for_a_job_with_no_user(db_session, other_user):
    theirs = _prompt(db_session, other_user, "private")

    resolved = resolve_active_prompt_record(None, db_session, str(theirs.uuid))

    assert resolved is None or resolved.id != theirs.id


@pytest.mark.parametrize("shared", [True, False], ids=["shared", "own"])
def test_own_and_shared_prompts_resolve(db_session, normal_user, other_user, shared):
    owner = other_user if shared else normal_user
    prompt = _prompt(db_session, owner, "usable", shared=shared)

    resolved = resolve_active_prompt_record(normal_user.id, db_session, str(prompt.uuid))

    assert resolved is not None
    assert resolved.id == prompt.id


def test_a_system_prompt_resolves_for_anyone(db_session, normal_user):
    _only_system_prompts(db_session, "general")
    system = (
        db_session.query(SummaryPrompt)
        .filter(SummaryPrompt.is_system_default.is_(True), SummaryPrompt.is_active.is_(True))
        .one()
    )

    assert resolve_active_prompt_record(normal_user.id, db_session, str(system.uuid)) == system
    assert resolve_active_prompt_record(None, db_session, str(system.uuid)) == system


def test_an_inactive_prompt_still_falls_back(db_session, normal_user):
    gone = _prompt(db_session, normal_user, "retired", active=False)

    resolved = resolve_active_prompt_record(normal_user.id, db_session, str(gone.uuid))

    assert resolved is None or resolved.id != gone.id


def test_the_last_resort_returns_a_general_prompt_when_one_exists(db_session):
    _only_system_prompts(db_session, "general", "speaker_identification")

    record = get_system_default_prompt_record(db_session)

    assert record is not None
    assert record.content_type == "general"


def test_the_last_resort_never_returns_an_internal_system_prompt(db_session):
    _only_system_prompts(db_session, "speaker_identification")

    assert get_system_default_prompt_record(db_session) is None


def test_no_system_prompt_at_all_is_none(db_session):
    _only_system_prompts(db_session)

    assert get_system_default_prompt_record(db_session) is None
