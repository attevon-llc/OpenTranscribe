"""``template_for_redispatch``: a second summary reuses the template of the first (plan 10.3)."""

from __future__ import annotations

import uuid

import pytest

from app.core.enums import FileStatus
from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.media import MediaFile
from app.models.prompt import SummaryPrompt
from app.services.summaries.summary_template_resolution import recorded_template_uuid
from app.services.summaries.summary_template_resolution import stamped_template_uuid
from app.services.summaries.summary_template_resolution import template_for_redispatch
from app.services.summaries.summary_template_resolution import template_stamp


@pytest.fixture
def make_file(db_session, normal_user):
    def _make(summary_data=None) -> MediaFile:
        row = MediaFile(
            user_id=normal_user.id,
            filename=f"tpl-{uuid.uuid4().hex[:8]}.mp3",
            storage_path=f"tpl/{uuid.uuid4().hex}.mp3",
            file_size=10,
            content_type="audio/mpeg",
            status=FileStatus.COMPLETED,
            summary_data=summary_data,
        )
        db_session.add(row)
        db_session.commit()
        db_session.refresh(row)
        return row

    return _make


def _prompt(db, owner, name, **kwargs) -> SummaryPrompt:
    row = SummaryPrompt(
        name=name,
        prompt_text=f"text of {name}",
        user_id=owner.id,
        content_type=kwargs.pop("content_type", "meeting"),
        **kwargs,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _stamped(prompt: SummaryPrompt) -> dict:
    return {"bluf": "b", "metadata": {"template": template_stamp(prompt)}}


def _collection_default(db, owner, media_file, prompt) -> None:
    collection = Collection(name=f"c-{uuid.uuid4().hex[:6]}", user_id=owner.id)
    collection.default_summary_prompt_id = prompt.id
    db.add(collection)
    db.flush()
    db.add(CollectionMember(collection_id=collection.id, media_file_id=media_file.id))
    db.commit()


def test_the_template_of_the_existing_summary_wins(db_session, normal_user, make_file):
    used = _prompt(db_session, normal_user, "standup")
    other = _prompt(db_session, normal_user, "collection default")
    mf = make_file(_stamped(used))
    _collection_default(db_session, normal_user, mf, other)

    assert template_for_redispatch(db_session, mf) == str(used.uuid)


def test_a_cleared_summary_falls_back_to_the_template_its_provenance_recorded(
    db_session, normal_user, make_file
):
    """Reprocess clears ``summary_data`` before it dispatches; the provenance entry survives."""
    used = _prompt(db_session, normal_user, "interview")
    default = _prompt(db_session, normal_user, "collection default")
    mf = make_file()
    mf.processing_provenance = {"v": 1, "steps": {"summary": {"template_uuid": str(used.uuid)}}}
    db_session.commit()
    _collection_default(db_session, normal_user, mf, default)

    assert template_for_redispatch(db_session, mf) == str(used.uuid)


def test_a_file_with_no_summary_takes_its_collection_default(db_session, normal_user, make_file):
    default = _prompt(db_session, normal_user, "collection default")
    mf = make_file()
    _collection_default(db_session, normal_user, mf, default)

    assert template_for_redispatch(db_session, mf) == str(default.uuid)


def test_no_template_anywhere_means_the_owners_own_default(db_session, make_file):
    assert template_for_redispatch(db_session, make_file()) is None


def test_a_deactivated_template_falls_through_to_the_next_candidate(
    db_session, normal_user, make_file
):
    used = _prompt(db_session, normal_user, "retired", is_active=False)
    default = _prompt(db_session, normal_user, "collection default")
    mf = make_file(_stamped(used))
    _collection_default(db_session, normal_user, mf, default)

    assert template_for_redispatch(db_session, mf) == str(default.uuid)


def test_a_template_the_owner_may_no_longer_use_is_not_reused(
    db_session, normal_user, other_user, make_file
):
    theirs = _prompt(db_session, other_user, "was shared, now private", is_shared=False)
    mf = make_file(_stamped(theirs))

    assert template_for_redispatch(db_session, mf) is None


def test_a_system_template_is_reused(db_session, normal_user, make_file):
    system = SummaryPrompt(
        name="sys", prompt_text="t", is_system_default=True, content_type="standup_test"
    )
    db_session.add(system)
    db_session.commit()
    mf = make_file(_stamped(system))

    assert template_for_redispatch(db_session, mf) == str(system.uuid)


@pytest.mark.parametrize(
    "summary_data",
    [None, {}, {"metadata": None}, {"metadata": {"template": "x"}}, {"metadata": {"template": {}}}],
)
def test_a_summary_without_a_stamp_names_no_template(summary_data):
    assert stamped_template_uuid(summary_data) is None


def test_the_stamp_carries_only_the_four_facts(db_session, normal_user):
    prompt = _prompt(db_session, normal_user, "standup", content_type="standup")

    stamp = template_stamp(prompt)

    assert set(stamp) == {"uuid", "name", "content_type", "prompt_text_sha256"}
    digest = stamp["prompt_text_sha256"]
    assert digest is not None
    assert digest == prompt.prompt_text_sha256
    assert len(digest) == 64


@pytest.mark.parametrize(
    "document",
    [None, {}, {"steps": None}, {"steps": {"summary": None}}, {"steps": {"summary": {}}}],
)
def test_a_provenance_without_a_summary_template_names_none(document):
    assert recorded_template_uuid(document) is None
