"""The substring searches read their trigram index, and treat ``%`` and ``_`` as text.

Needs Postgres. Each search is run over ``plan_worlds.LIBRARY_SEED`` (50,000 files, a 20,052-account
directory) in natural mode, as the request role, with a term that matches one or two rows: the plan
must read the ``gin_trgm_ops`` indexes and a handful of rows. The control drops those indexes and
runs the same call: the plan then reads the table (a sequential scan, or the ordered keyset walk
filtering every row), so the assertion can fail. A term under three characters has no trigram; it
is answered correctly and left to the keyset page, which a common term fills at once.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime

import plan_worlds as pw
import pytest
from app_plan import capture
from app_plan import explain_last
from app_plan import render
from app_plan import rows_read
from plan_worlds import LIBRARY_SEED
from plan_worlds import index_names_read
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import text

from app.core.tenancy import UNSCOPED
from app.db import concurrent_indexes
from app.db import trigram_indexes as ti
from app.models.media import MediaFile
from app.services.access.permission_service import org_scope_pred
from app.services.accounts import user_queries as uq
from app.services.files import admin_file_queries as afq
from app.services.files.admin_file_search import search_files_for_admin
from app.services.files.admin_file_search import title_or_filename_matches

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

PAGE = 50
#: A page of matches reads at most this many rows of the searched table.
INDEXED_READ = 100

FILE_INDEXES = {s.name for s in ti.MEDIA_FILE_TRIGRAM_INDEXES}
USER_INDEXES = {s.name for s in ti.USER_TRIGRAM_INDEXES}

#: The last file of each big owner: ``lib-19999.wav`` exists twice and no other name holds it.
RARE_FILE_TERM = f"lib-{pw.BIG_FILES - 1}"
#: ``plan-lib-dir-19999@example.com``: one directory account (a member of organization B).
RARE_ACCOUNT_TERM = f"dir-{pw.DIRECTORY_USERS - 1:05d}"


def _count(db, table: str) -> int:
    return int(db.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())


def _drop(db, names: set[str]) -> None:
    db.execute(text(f"DROP INDEX {', '.join(sorted(names))}"))


def _check(
    db, plan, *, table: str, names: set[str], dropped: bool, searched: int | None = None
) -> None:
    """``searched``: the rows the search spans (the tenant's files), the whole table if None."""
    total = (
        searched if searched is not None else _count(db, f'"{table}"' if table == "user" else table)
    )
    read = rows_read(plan, table)
    if dropped:
        assert not names & index_names_read(plan), render(plan)
        assert read >= total // 2, render(plan)
    else:
        assert names <= index_names_read(plan), f"{sorted(names)} not read\n{render(plan)}"
        assert read <= INDEXED_READ, render(plan)


@pytest.mark.parametrize("dropped", [False, True], ids=["indexed", "index-dropped"])
@pytest.mark.parametrize("scope", ["instance", "organization"])
def test_the_file_picker_reads_the_trigram_indexes(seed_session, seed_handle, scope, dropped):
    db = seed_session
    organization = UNSCOPED if scope == "instance" else seed_handle["org_b"]
    where = [title_or_filename_matches(RARE_FILE_TERM)]
    tenant = org_scope_pred(MediaFile.organization_id, organization)
    if tenant is not None:
        where.append(tenant)
    matches, _ = search_files_for_admin(
        db, search=RARE_FILE_TERM, organization_id=organization, limit=PAGE
    )
    assert 1 <= len(matches) <= 2
    assert all(RARE_FILE_TERM in str(m.file.filename) for m in matches)

    if dropped:
        _drop(db, FILE_INDEXES)
    plan = explain_last(
        db, lambda: afq.admin_file_match_rows(db, where, cursor=None, limit=PAGE), analyze=True
    )
    # Without the index an organization's search reads that organization's files, not the
    # other tenant's: the control weighs the tenant it searched.
    searched = int(
        db.execute(select(func.count()).select_from(MediaFile).where(*where[1:])).scalar_one()
    )
    _check(db, plan, table="media_file", names=FILE_INDEXES, dropped=dropped, searched=searched)


@pytest.mark.parametrize("dropped", [False, True], ids=["indexed", "index-dropped"])
def test_the_admin_account_search_reads_the_trigram_indexes(seed_session, dropped):
    db = seed_session

    def search():
        return uq.search_users_paginated(
            db,
            text_query=RARE_ACCOUNT_TERM,
            role=None,
            auth_type=None,
            is_active=None,
            cursor=None,
            limit=PAGE,
        )

    users, cursor = search()
    assert [u.email for u in users] == [f"plan-lib-{RARE_ACCOUNT_TERM}@example.com"]
    assert cursor is None

    if dropped:
        _drop(db, USER_INDEXES)
    _check(
        db,
        explain_last(db, search, analyze=True),
        table="user",
        names=USER_INDEXES,
        dropped=dropped,
    )


@pytest.mark.parametrize("dropped", [False, True], ids=["indexed", "index-dropped"])
def test_the_personal_scope_directory_search_reads_the_trigram_indexes(
    seed_session, seed_handle, dropped
):
    """The share picker for an account outside any organization: candidates are the accounts
    with no membership. The world's directory accounts all belong to an organization, so the
    searched account leaves its own first: the search still weighs the whole directory."""
    db, h = seed_session, seed_handle
    db.execute(
        text(
            "DELETE FROM organization_membership WHERE user_id = "
            '(SELECT id FROM "user" WHERE email = :e)'
        ),
        {"e": f"plan-lib-{RARE_ACCOUNT_TERM}@example.com"},
    )

    def search():
        return uq.search_directory(
            db,
            text_query=RARE_ACCOUNT_TERM,
            caller_user_id=h["big_a"],
            org_id=None,
            is_org_context=False,
        )

    assert [u.email for u in search()] == [f"plan-lib-{RARE_ACCOUNT_TERM}@example.com"]

    if dropped:
        _drop(db, USER_INDEXES)
    _check(
        db,
        explain_last(db, search, analyze=True),
        table="user",
        names=USER_INDEXES,
        dropped=dropped,
    )


def test_the_builders_extension_check_reads_the_catalog(seed_session):
    """The guard that skips a trigram build asks ``pg_extension`` by name, so it is true for
    the installed extension and false for any other."""
    conn = seed_session.connection()
    assert concurrent_indexes.extension_installed(conn, ti.EXTENSION)
    assert not concurrent_indexes.extension_installed(conn, "no_such_extension")
    captured = capture(seed_session, lambda: concurrent_indexes.extension_installed(conn, "x"))
    assert [c.parameters for c in captured] == [{"n": "x"}]


# --- terms the index cannot serve, and wildcards that are text -------------------------------


def test_a_term_under_three_characters_is_still_answered(seed_session):
    """No trigram to look up: the keyset page answers it, and a common term fills the page."""
    db = seed_session

    matches, cursor = search_files_for_admin(db, search="li", organization_id=UNSCOPED, limit=PAGE)
    assert len(matches) == PAGE and cursor is not None
    assert all("li" in str(m.file.filename).lower() for m in matches)
    users, _ = uq.search_users_paginated(
        db, text_query="pl", role=None, auth_type=None, is_active=None, cursor=None, limit=PAGE
    )
    assert len(users) == PAGE


def _user(db, label: str) -> str:
    email = f"trgm-lit-{uuid_pkg.uuid4().hex[:8]}@example.com"
    db.execute(
        text(
            'INSERT INTO "user" (uuid, email, hashed_password, full_name, is_active, '
            "is_superuser, role, platform_super_admin_link_authorized, auth_type, "
            "allow_local_fallback, must_change_password, email_verified, created_at, updated_at) "
            "VALUES (gen_random_uuid(), :e, 'x', :n, true, false, 'user', false, 'local', false, "
            "false, true, now(), now())"
        ),
        {"e": email, "n": label},
    )
    return email


def _file(db, owner: int, name: str) -> None:
    db.execute(
        text(
            "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, "
            "content_type, status, upload_time) VALUES (gen_random_uuid(), :u, :n, :p, 1, "
            "'audio/wav', 'completed', :t)"
        ),
        {
            "u": owner,
            "n": name,
            "p": f"trgm-lit/{uuid_pkg.uuid4()}",
            "t": datetime(2026, 1, 1, tzinfo=UTC),
        },
    )


@pytest.mark.parametrize(
    ("typed", "literal", "lookalike"),
    [("50%", "trgm-lit 50% off", "trgm-lit 50x off"), ("a_b", "trgm-lit a_b", "trgm-lit axb")],
)
def test_percent_and_underscore_match_themselves_in_both_searches(
    seed_session, seed_handle, typed, literal, lookalike
):
    db = seed_session
    wanted = _user(db, literal)
    _user(db, lookalike)

    users, _ = uq.search_users_paginated(
        db, text_query=typed, role=None, auth_type=None, is_active=None, cursor=None, limit=PAGE
    )
    assert [u.email for u in users] == [wanted]
    shared = uq.search_directory(
        db,
        text_query=typed,
        caller_user_id=seed_handle["big_a"],
        org_id=None,
        is_org_context=False,
    )
    assert [u.email for u in shared] == [wanted]

    _file(db, seed_handle["big_a"], f"{literal}.wav")
    _file(db, seed_handle["big_a"], f"{lookalike}.wav")
    files, _ = search_files_for_admin(db, search=typed, organization_id=UNSCOPED, limit=PAGE)
    assert [str(m.file.filename) for m in files] == [f"{literal}.wav"]
