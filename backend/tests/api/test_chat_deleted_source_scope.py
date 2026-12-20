"""What a destroy does to a chat's scopes, history and metadata, by reason (issue #1213).

Real Postgres, real routes; the stores behind ``purge_media_file`` are stubbed as in
``test_chat_deleted_source_policy.py`` (which covers the answer text). The owner's ruling: a
recording destroyed on a LEGAL ground (GDPR erasure) takes everything derived from it, a
recording destroyed any other way leaves the chat as the reader left it.

(h) an erasure removes the recording from conversation and project scopes;
(i) a scope that named only that recording is then unavailable (409), never "all accessible",
    and never the project's scope;
(j) NEGATIVE: an ordinary purge leaves the answer, the metadata and both scopes untouched;
(k) NEGATIVE: trash and restore change no chat row;
(l) an answer that only replayed an erased answer as history is withdrawn with it;
(m) a taken-down answer is not replayed to the model;
(n) a scope with a collection beside the erased recording keeps the collection;
(o) a recording stored under an upper-case uuid is still found;
(p) the text-bearing diagnostics (speaker names, rewritten query, plan) die with the answer and
    stay hidden while it is hidden; counts and timings stay.
"""

from __future__ import annotations

import json
import uuid as uuid_pkg
from typing import Any

import pytest
from fastapi import status
from fixtures.chat_derived_rows import ANSWER
from fixtures.chat_derived_rows import REASONING
from fixtures.chat_derived_rows import answer_in
from fixtures.chat_derived_rows import assistant_over_http
from fixtures.chat_derived_rows import conversation
from fixtures.chat_derived_rows import media_file
from fixtures.chat_derived_rows import message_row
from fixtures.chat_derived_rows import project
from fixtures.chat_derived_rows import scope_of
from fixtures.chat_derived_rows import silence_external_stores

from app.api.endpoints.chat.common import resolve_effective_scope
from app.models.chat import ChatConversation
from app.services.chat import message_source_queries
from app.services.chat.context_resolver import ChatScopeUnavailableError
from app.services.chat.conversation_queries import history_for_prompt
from app.services.files import file_cleanup_service as fcs
from app.services.privacy import gdpr_erasure_steps

pytestmark = pytest.mark.xdist_group("chat_deleted_source_scope")

RESOLUTION = {"matched": ["Dana Whitfield"], "ambiguous": []}
#: Every ``msg_metadata`` key that carries text derived from the recording or the question.
TEXT_BEARING_METADATA = {
    "speaker_resolution": RESOLUTION,
    "speakers_filtered": ["Dana Whitfield"],
    "rewritten_query": "what did Dana Whitfield say about the merger",
    "plan": {"steps": ["speaker:Dana Whitfield"]},
    # A real speaker name nested in a count block (aggregation_speakers.py writes it).
    "aggregation": {
        "shape": "talk_time",
        "count": 3,
        "coverage": {"speaker_not_found": "Zara Whitfield", "tied_at_top": 2},
    },
}
#: What survives: the counts of that block, none of its text.
KEPT_AGGREGATION = {"shape": "talk_time", "count": 3, "coverage": {"tied_at_top": 2}}


@pytest.fixture
def quiet_stores(monkeypatch):
    silence_external_stores(monkeypatch)


def _erase(db_session, *files) -> dict[str, Any]:
    summary: dict[str, Any] = {"legal_holds_skipped": 0, "errors": [], "media_files_deleted": 0}
    gdpr_erasure_steps._purge_files(db_session, list(files), summary)
    assert summary["media_files_deleted"] == len(files), summary
    return summary


def _files(scope: dict) -> list[str]:
    return list((scope or {}).get("file_uuids") or [])


def test_h_an_erasure_removes_the_recording_from_conversation_and_project_scopes(
    normal_user, db_session, quiet_stores
):
    gone, kept = media_file(db_session, normal_user), media_file(db_session, normal_user)
    both = {"file_uuids": [str(gone.uuid), str(kept.uuid)]}
    only = {"file_uuids": [str(gone.uuid)]}
    conv_both = conversation(db_session, normal_user, scope=both)
    conv_only = conversation(db_session, normal_user, scope=only)
    conv_other = conversation(db_session, normal_user, scope={"file_uuids": [str(kept.uuid)]})
    proj_both = project(db_session, normal_user, scope=both)
    proj_only = project(db_session, normal_user, scope=only)

    _erase(db_session, gone)

    assert scope_of(db_session, "chat_conversation", conv_both.id) == (
        {"file_uuids": [str(kept.uuid)]},
        None,
    )
    scope, withdrawn_at = scope_of(db_session, "chat_conversation", conv_only.id)
    assert _files(scope) == [] and withdrawn_at is not None
    assert scope_of(db_session, "chat_conversation", conv_other.id)[1] is None
    assert _files(scope_of(db_session, "chat_project", proj_both.id)[0]) == [str(kept.uuid)]
    scope, withdrawn_at = scope_of(db_session, "chat_project", proj_only.id)
    assert _files(scope) == [] and withdrawn_at is not None


def test_i_a_scope_that_named_only_the_erased_recording_is_unavailable_not_everything(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    gone, kept = media_file(db_session, normal_user), media_file(db_session, normal_user)
    proj = project(db_session, normal_user, scope={"file_uuids": [str(kept.uuid)]})
    own = conversation(
        db_session, normal_user, scope={"file_uuids": [str(gone.uuid)]}, project=proj
    )
    control = conversation(
        db_session, normal_user, scope={"file_uuids": [str(kept.uuid)]}, project=proj
    )

    _erase(db_session, gone)
    db_session.refresh(own)

    with pytest.raises(ChatScopeUnavailableError):
        resolve_effective_scope(own, proj)
    detail = client.get(f"/api/chat/conversations/{own.uuid}", headers=user_token_headers)
    assert detail.status_code == status.HTTP_200_OK, detail.text
    assert detail.json()["scope_unavailable"] is True
    live = client.get(f"/api/chat/conversations/{control.uuid}", headers=user_token_headers)
    assert live.json()["scope_unavailable"] is False
    assert resolve_effective_scope(control, proj).file_uuids == [str(kept.uuid)]


def test_i_an_inherited_project_scope_that_was_erased_is_unavailable_too(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    gone = media_file(db_session, normal_user)
    proj = project(db_session, normal_user, scope={"file_uuids": [str(gone.uuid)]})
    inheriting = conversation(db_session, normal_user, scope={}, project=proj)

    _erase(db_session, gone)
    db_session.refresh(inheriting)
    db_session.refresh(proj)

    with pytest.raises(ChatScopeUnavailableError):
        resolve_effective_scope(inheriting, proj)
    detail = client.get(f"/api/chat/conversations/{inheriting.uuid}", headers=user_token_headers)
    assert detail.json()["scope_unavailable"] is True


def test_i_the_detail_says_whose_scope_is_unavailable(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    """ "Search all my recordings" clears the conversation's own scope, which then inherits the
    project's: if the project's scope is the dead one, the banner must send the user there."""
    gone, kept = media_file(db_session, normal_user), media_file(db_session, normal_user)
    dead_project = project(db_session, normal_user, scope={"file_uuids": [str(gone.uuid)]})
    live_project = project(db_session, normal_user, scope={"file_uuids": [str(kept.uuid)]})
    inheriting = conversation(db_session, normal_user, scope={}, project=dead_project)
    own = conversation(
        db_session, normal_user, scope={"file_uuids": [str(gone.uuid)]}, project=live_project
    )
    healthy = conversation(db_session, normal_user, scope={}, project=live_project)
    _erase(db_session, gone)

    def reason(conv):
        response = client.get(f"/api/chat/conversations/{conv.uuid}", headers=user_token_headers)
        assert response.status_code == status.HTTP_200_OK, response.text
        return response.json()["scope_unavailable"], response.json()["scope_unavailable_reason"]

    assert reason(inheriting) == (True, "project")
    assert reason(own) == (True, "conversation")
    assert reason(healthy) == (False, None)


def test_i_a_project_scope_that_died_by_an_ordinary_delete_is_also_the_projects(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    gone = media_file(db_session, normal_user)
    proj = project(db_session, normal_user, scope={"file_uuids": [str(gone.uuid)]})
    inheriting = conversation(db_session, normal_user, scope={}, project=proj)
    assert fcs.purge_media_file(db_session, gone)["deleted"] is True

    response = client.get(f"/api/chat/conversations/{inheriting.uuid}", headers=user_token_headers)

    assert response.json()["scope_unavailable"] is True
    assert response.json()["scope_unavailable_reason"] == "project"


def test_i_choosing_a_new_scope_makes_the_conversation_usable_again(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    gone, kept = media_file(db_session, normal_user), media_file(db_session, normal_user)
    conv = conversation(db_session, normal_user, scope={"file_uuids": [str(gone.uuid)]})
    _erase(db_session, gone)

    response = client.patch(
        f"/api/chat/conversations/{conv.uuid}",
        headers=user_token_headers,
        json={"scope": {"file_uuids": [str(kept.uuid)]}},
    )

    assert response.status_code == status.HTTP_200_OK, response.text
    assert scope_of(db_session, "chat_conversation", conv.id)[1] is None
    assert response.json()["scope"]["file_uuids"] == [str(kept.uuid)]


def test_j_an_ordinary_purge_leaves_the_answer_the_metadata_and_the_scopes_alone(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    gone, kept = media_file(db_session, normal_user), media_file(db_session, normal_user)
    scope = {"file_uuids": [str(gone.uuid), str(kept.uuid)]}
    metadata = {"speaker_resolution": RESOLUTION, "files_searched": 2}
    conv = conversation(db_session, normal_user, scope=scope)
    proj = project(db_session, normal_user, scope=scope)
    message_id = answer_in(db_session, conv, [(gone, True)], metadata=metadata)

    assert fcs.purge_media_file(db_session, gone)["deleted"] is True

    row = message_row(db_session, message_id)
    assert (row.content, row.reasoning_content) == (ANSWER, REASONING)
    assert row.msg_metadata == metadata
    assert row.source_state == "source_deleted"
    assert scope_of(db_session, "chat_conversation", conv.id) == (scope, None)
    assert scope_of(db_session, "chat_project", proj.id) == (scope, None)
    served = assistant_over_http(client, user_token_headers, str(conv.uuid))
    assert served["msg_metadata"] == metadata


def test_k_trash_and_restore_change_no_chat_row(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    trashed = media_file(db_session, normal_user)
    scope = {"file_uuids": [str(trashed.uuid)]}
    conv = conversation(db_session, normal_user, scope=scope)
    message_id = answer_in(
        db_session, conv, [(trashed, True)], metadata={"speaker_resolution": RESOLUTION}
    )

    def snapshot():
        row = message_row(db_session, message_id)
        return (
            row.content,
            row.reasoning_content,
            row.msg_metadata,
            row.source_state,
            scope_of(db_session, "chat_conversation", conv.id),
        )

    before = snapshot()
    response = client.delete(f"/api/files/{trashed.uuid}", headers=user_token_headers)
    assert response.status_code == status.HTTP_204_NO_CONTENT, response.text
    db_session.expire_all()
    assert trashed.deleted_at is not None, "the file must really be in the trash"
    assert snapshot() == before

    restored = client.post(f"/api/files/{trashed.uuid}/restore", headers=user_token_headers)
    assert restored.status_code == status.HTTP_200_OK, restored.text
    db_session.expire_all()
    assert trashed.deleted_at is None
    assert snapshot() == before


def test_l_an_answer_that_only_replayed_an_erased_answer_is_withdrawn_with_it(
    normal_user, db_session, quiet_stores
):
    gone, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    conv = conversation(db_session, normal_user)
    first = answer_in(db_session, conv, [(gone, True)])
    replaying = answer_in(db_session, conv, [(other, False)])
    unrelated = answer_in(db_session, conv, [(other, True)])
    message_source_queries.inherit_message_sources(db_session, replaying, [first])
    db_session.commit()

    _erase(db_session, gone)

    assert message_row(db_session, first).source_state == "withdrawn"
    withdrawn = message_row(db_session, replaying)
    assert (withdrawn.content, withdrawn.source_state) == ("", "withdrawn")
    assert message_row(db_session, unrelated).content == ANSWER


def test_l_inherited_sources_carry_the_chain_forward_and_are_idempotent(
    normal_user, db_session, quiet_stores
):
    gone = media_file(db_session, normal_user)
    conv = conversation(db_session, normal_user)
    first = answer_in(db_session, conv, [(gone, True)])
    second = answer_in(db_session, conv, [])
    third = answer_in(db_session, conv, [])

    message_source_queries.inherit_message_sources(db_session, second, [first])
    message_source_queries.inherit_message_sources(db_session, second, [first])
    message_source_queries.inherit_message_sources(db_session, third, [second])
    db_session.commit()

    _erase(db_session, gone)

    assert message_row(db_session, third).source_state == "withdrawn"


def test_m_a_taken_down_answer_is_not_replayed_to_the_model(normal_user, db_session):
    watched = media_file(db_session, normal_user)
    conv = conversation(db_session, normal_user)
    message_id = answer_in(db_session, conv, [(watched, True)])

    before = history_for_prompt(db_session, conv.id, max_turns=10)
    assert ANSWER in [m["content"] for m in before.messages], "control: it is replayed normally"
    assert message_id in before.message_ids

    watched.is_quarantined = True
    db_session.commit()
    during = history_for_prompt(db_session, conv.id, max_turns=10)

    assert ANSWER not in [m["content"] for m in during.messages]
    assert message_id not in during.message_ids

    watched.is_quarantined = False
    db_session.commit()
    assert ANSWER in [m["content"] for m in history_for_prompt(db_session, conv.id, 10).messages]


def test_m_dropping_an_answer_drops_the_question_it_answered_too(normal_user, db_session):
    """Otherwise the model is shown two user turns in a row."""
    watched, other = media_file(db_session, normal_user), media_file(db_session, normal_user)
    conv = conversation(db_session, normal_user)
    answer_in(db_session, conv, [(watched, True)])  # question 1 + hidden answer 1
    kept = answer_in(db_session, conv, [(other, True)])  # question 2 + answer 2
    watched.is_quarantined = True
    db_session.commit()

    history = history_for_prompt(db_session, conv.id, max_turns=10)

    assert [m["role"] for m in history.messages] == ["user", "assistant"]
    assert history.message_ids[-1] == kept


def test_m_a_withdrawn_answer_is_not_replayed_even_if_text_survived(normal_user, db_session):
    watched = media_file(db_session, normal_user)
    conv = conversation(db_session, normal_user)
    message_id = answer_in(db_session, conv, [(watched, True)])
    row = message_row(db_session, message_id)
    row.source_state = "withdrawn"
    db_session.commit()

    history = history_for_prompt(db_session, conv.id, max_turns=10)

    assert ANSWER not in [m["content"] for m in history.messages]
    assert message_id not in history.message_ids


def test_n_a_collection_beside_the_erased_recording_keeps_the_scope_alive(
    normal_user, db_session, quiet_stores
):
    gone = media_file(db_session, normal_user)
    collection = str(uuid_pkg.uuid4())
    scope = {"file_uuids": [str(gone.uuid)], "collection_uuids": [collection]}
    conv = conversation(db_session, normal_user, scope=scope)
    proj = project(db_session, normal_user, scope=scope)

    _erase(db_session, gone)
    db_session.refresh(conv)

    stored, withdrawn_at = scope_of(db_session, "chat_conversation", conv.id)
    assert (_files(stored), stored["collection_uuids"], withdrawn_at) == ([], [collection], None)
    assert scope_of(db_session, "chat_project", proj.id)[1] is None
    assert resolve_effective_scope(conv, None).collection_uuids == [collection]


def test_n_a_scope_with_json_null_axes_is_stripped_without_an_error(
    normal_user, db_session, quiet_stores
):
    """Rows exist whose collection or tag list is JSON ``null``; ``jsonb_array_length`` of a
    scalar raises, which would have failed the destroy."""
    gone = media_file(db_session, normal_user)
    scope = {"file_uuids": [str(gone.uuid)], "collection_uuids": None, "tag_names": None}
    conv = conversation(db_session, normal_user, scope=scope)
    proj = project(db_session, normal_user, scope=scope)

    _erase(db_session, gone)

    for table, row_id in (("chat_conversation", conv.id), ("chat_project", proj.id)):
        stored, withdrawn_at = scope_of(db_session, table, row_id)
        assert _files(stored) == [] and withdrawn_at is not None, table


def test_o_a_scope_created_with_an_upper_case_uuid_is_still_found(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    gone = media_file(db_session, normal_user)
    created = client.post(
        "/api/chat/conversations",
        headers=user_token_headers,
        json={"scope": {"file_uuids": [str(gone.uuid).upper()]}},
    )
    assert created.status_code == status.HTTP_201_CREATED, created.text
    conv = db_session.query(ChatConversation).filter_by(uuid=created.json()["uuid"]).one()
    assert _files(conv.context) == [str(gone.uuid)], "stored lower-case"

    _erase(db_session, gone)

    stored, withdrawn_at = scope_of(db_session, "chat_conversation", conv.id)
    assert _files(stored) == [] and withdrawn_at is not None


def test_p_an_erasure_removes_the_resolved_speaker_names_and_keeps_the_rest(
    client, user_token_headers, normal_user, db_session, quiet_stores
):
    gone = media_file(db_session, normal_user)
    conv = conversation(db_session, normal_user)
    message_id = answer_in(
        db_session,
        conv,
        [(gone, True)],
        metadata={**TEXT_BEARING_METADATA, "unlisted_diagnostic": "words", "files_searched": 1},
    )

    _erase(db_session, gone)

    kept = {"aggregation": KEPT_AGGREGATION, "files_searched": 1}
    assert message_row(db_session, message_id).msg_metadata == kept
    served = assistant_over_http(client, user_token_headers, str(conv.uuid))
    assert served["msg_metadata"] == kept
    assert "Zara" not in json.dumps(served["msg_metadata"])


def test_p_a_takedown_hides_the_speaker_names_at_read_time_and_lifting_it_restores_them(
    client, user_token_headers, normal_user, db_session
):
    watched = media_file(db_session, normal_user)
    conv = conversation(db_session, normal_user)
    metadata = {**TEXT_BEARING_METADATA, "files_searched": 1}
    message_id = answer_in(db_session, conv, [(watched, False)], metadata=metadata)
    watched.is_quarantined = True
    db_session.commit()

    hidden = assistant_over_http(client, user_token_headers, str(conv.uuid))
    assert hidden["msg_metadata"] == {"aggregation": KEPT_AGGREGATION, "files_searched": 1}
    assert "Zara" not in json.dumps(hidden["msg_metadata"])
    assert message_row(db_session, message_id).msg_metadata == metadata  # nothing rewritten

    watched.is_quarantined = False
    db_session.commit()
    restored = assistant_over_http(client, user_token_headers, str(conv.uuid))
    assert restored["msg_metadata"] == metadata
