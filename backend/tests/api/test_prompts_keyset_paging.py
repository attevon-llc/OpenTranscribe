"""``GET /prompts`` and ``GET /prompts/shared/library`` page by keyset cursor.

Needs the migrated Postgres (pending the wave run). Red against the OFFSET routes: they ignored
``cursor``, so a walk served page 1 again, and the orders had no ``id`` tie-break (two prompts
with one name could swap between pages). The plan half EXPLAINs the captured page statements
with ``enable_seqscan = off`` (``tests/app_plan.py``).
"""

from __future__ import annotations

import uuid

from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from fixtures.keyset_walk import api_fetch
from fixtures.keyset_walk import assert_each_once
from fixtures.keyset_walk import walk_pages
from sqlalchemy import text

from app.models.prompt import SummaryPrompt
from app.models.user import User
from app.services.summaries.summary_prompt_queries import list_prompts_page
from app.services.summaries.summary_prompt_queries import shared_library_page


def _prompt(db, owner, name: str, **columns) -> SummaryPrompt:
    row = SummaryPrompt(
        uuid=uuid.uuid4(),
        user_id=owner.id,
        name=name,
        prompt_text="Summarize {transcript}",
        content_type="general",
        is_system_default=False,
        is_active=True,
        **columns,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_a_prompt_created_between_two_pages_is_neither_repeated_nor_skipped(
    client, user_token_headers, normal_user, db_session
):
    # Two prompts share a name: only the id tie-break keeps them apart across pages.
    originals = [_prompt(db_session, normal_user, n) for n in ("b", "b", "c", "d", "e")]
    fetch = api_fetch(
        client,
        "/api/prompts",
        params={"limit": 2, "include_system": False, "include_shared": False},
        headers=user_token_headers,
        items="prompts",
    )

    seen = walk_pages(fetch, between=lambda: _prompt(db_session, normal_user, "a"))

    original = {str(p.uuid) for p in originals}
    assert_each_once([k for k in seen if k in original], original)
    assert len(seen) == len(set(seen))


def test_a_foreign_cursor_is_422_on_both_prompt_lists(client, user_token_headers):
    for path in ("/api/prompts", "/api/prompts/shared/library"):
        response = client.get(path, params={"cursor": "zz"}, headers=user_token_headers)
        assert response.status_code == 422, (path, response.text)


def _other_users(db, n: int) -> list[int]:
    users = [
        User(
            email=f"ksprompt_{uuid.uuid4().hex[:10]}@example.com",
            full_name="prompt owner",
            hashed_password="x",
            is_active=True,
            role="user",
        )
        for _ in range(n)
    ]
    db.add_all(users)
    db.flush()
    return [u.id for u in users]


def test_the_prompt_page_reads_the_callers_prompts_by_index(ddl_session, ddl_normal_user):
    # 3,000 prompts for each of 20 owners. With the caller's prompts alone ``user_id = :user``
    # matches every row, so walking an index in the page's sort order and filtering costs the
    # same as the user index and the planner rightly takes it; the test then says nothing.
    owners = [ddl_normal_user.id, *_other_users(ddl_session, 19)]
    ddl_session.execute(
        text(
            "INSERT INTO summary_prompt (uuid, user_id, name, prompt_text, content_type, "
            "is_system_default, is_active, is_shared, usage_count) "
            "SELECT gen_random_uuid(), (:owners)[1 + g % 20], 'p' || g, 'x', 'general', "
            "false, true, false, 0 FROM generate_series(1, 20 * 3000) g"
        ),
        {"owners": owners},
    )
    ddl_session.execute(text("ANALYZE summary_prompt"))
    conditions = [SummaryPrompt.user_id == ddl_normal_user.id]
    first, cursor = list_prompts_page(ddl_session, conditions, None, 100)
    assert len(first) == 100 and cursor is not None

    plan = explain_last(
        ddl_session, lambda: list_prompts_page(ddl_session, conditions, cursor, 100), forced=True
    )

    assert_index_used(plan, "idx_summary_prompt_user_id")
    assert_no_seq_scan(plan, "summary_prompt")


def test_the_shared_library_page_reads_by_index(ddl_session, ddl_normal_user):
    visible = SummaryPrompt.user_id == ddl_normal_user.id
    plan = explain_last(
        ddl_session,
        lambda: shared_library_page(
            ddl_session,
            visible,
            content_type=None,
            tags=None,
            search=None,
            sort_by="name",
            cursor=None,
            limit=50,
        ),
        forced=True,
    )
    assert_no_seq_scan(plan, "summary_prompt")
