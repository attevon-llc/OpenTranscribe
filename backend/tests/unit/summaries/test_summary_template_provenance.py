"""A persisted summary names the template that made it, and curated templates get the envelope.

Runs the real ``_persist_summary`` against Postgres, faking only its session factory (pointed at
the test session) and the task-row bookkeeping. The assertions read the stored rows: the summary
JSON, ``summary_schema_version`` and the ``summary`` entry of ``processing_provenance``.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

from app.models.media import MediaFile
from app.models.prompt import SummaryPrompt
from app.services.summaries.summary_envelope import ENVELOPE_KEYS


@pytest.fixture
def persist(monkeypatch, db_session):
    from app.tasks.summaries import summarization

    @contextmanager
    def _scope():
        yield db_session
        db_session.commit()

    monkeypatch.setattr(summarization, "session_scope", _scope)
    monkeypatch.setattr(
        "app.services.jobs.task_status.update_task_status_with_duration",
        lambda *a, **k: (None, None),
    )

    def _run(media_file, summary, prompt_uuid, provenance=None):
        summarization._persist_summary(
            media_file.id, media_file.user_id, "task-1", summary, prompt_uuid, provenance
        )
        db_session.expire_all()
        return db_session.get(MediaFile, media_file.id)

    return _run


@pytest.fixture
def media(db_session, normal_user) -> MediaFile:
    row = MediaFile(
        user_id=normal_user.id,
        filename="tpl.wav",
        storage_path=f"x/{uuid.uuid4().hex}.wav",
        file_size=1,
        content_type="audio/wav",
        status="completed",
    )
    db_session.add(row)
    db_session.commit()
    return row


def _prompt(db, owner, *, envelope_version=None) -> SummaryPrompt:
    row = SummaryPrompt(
        name="Standup",
        prompt_text="Summarize the standup",
        user_id=owner.id,
        content_type="meeting",
        envelope_version=envelope_version,
    )
    db.add(row)
    db.commit()
    return row


def _summary() -> dict:
    return {"bluf": "b", "free_section": ["x"], "metadata": {"provider": "vllm"}}


def test_a_curated_template_gets_the_envelope_and_schema_version_two(
    persist, db_session, normal_user, media
):
    template = _prompt(db_session, normal_user, envelope_version=1)

    stored = persist(media, _summary(), str(template.uuid))

    assert stored.summary_schema_version == 2
    assert set(stored.summary_data) >= set(ENVELOPE_KEYS) | {"free_section"}
    assert stored.summary_data["metadata"]["envelope_filled"] == [
        k for k in ENVELOPE_KEYS if k != "bluf"
    ]
    assert stored.summary_data["metadata"]["provider"] == "vllm"


def test_a_user_authored_template_is_stored_exactly_as_the_model_wrote_it(
    persist, db_session, normal_user, media
):
    template = _prompt(db_session, normal_user, envelope_version=None)

    stored = persist(media, _summary(), str(template.uuid))

    assert stored.summary_schema_version == 1
    assert set(stored.summary_data) == {"bluf", "free_section", "metadata"}
    assert "envelope_filled" not in stored.summary_data["metadata"]


def test_the_summary_records_which_template_and_which_text_made_it(
    persist, db_session, normal_user, media
):
    template = _prompt(db_session, normal_user)

    stored = persist(media, _summary(), str(template.uuid), {"provider": "vllm", "model": "m"})

    stamp = stored.summary_data["metadata"]["template"]
    assert stamp == {
        "uuid": str(template.uuid),
        "name": "Standup",
        "content_type": "meeting",
        "prompt_text_sha256": template.prompt_text_sha256,
    }
    step = stored.processing_provenance["steps"]["summary"]
    assert step["template_uuid"] == str(template.uuid)
    assert step["provider"] == "vllm"


def test_the_template_is_recorded_even_when_the_llm_facts_are_not(
    persist, db_session, normal_user, media
):
    template = _prompt(db_session, normal_user)

    stored = persist(media, _summary(), str(template.uuid), None)

    assert stored.processing_provenance["steps"]["summary"]["template_uuid"] == str(template.uuid)


def test_no_resolvable_template_stamps_nothing_and_keeps_version_one(persist, media, monkeypatch):
    # "No resolvable template" is the case under test, so it is made true: with none named, the
    # resolver falls back to the deployment's active default, and a database that holds a
    # curated default (any stack that was seeded) would resolve one and write the envelope.
    monkeypatch.setattr(
        "app.services.summaries.prompt_manager.resolve_active_prompt_record", lambda *_a, **_k: None
    )

    stored = persist(media, _summary(), None)

    assert stored.summary_schema_version == 1
    assert "template" not in stored.summary_data["metadata"]
    assert stored.processing_provenance is None


def test_the_template_used_is_counted_once(persist, db_session, normal_user, media):
    template = _prompt(db_session, normal_user)

    persist(media, _summary(), str(template.uuid))

    db_session.refresh(template)
    assert template.usage_count == 1


def test_the_prompt_digest_follows_an_edit_of_its_text(db_session, normal_user):
    template = _prompt(db_session, normal_user)
    before = template.prompt_text_sha256

    template.prompt_text = "A different instruction"
    db_session.commit()

    assert template.prompt_text_sha256 is not None
    assert template.prompt_text_sha256 != before
    assert len(template.prompt_text_sha256) == 64
