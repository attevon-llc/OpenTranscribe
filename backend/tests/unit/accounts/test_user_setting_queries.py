"""Per-user key/value setting queries in ``services.user_setting_queries``, against a real database."""

from __future__ import annotations

from sqlalchemy import event

from app.services.accounts import user_setting_queries as q


def _commits(db_session, action):
    commits: list[int] = []

    def count(_session):
        commits.append(1)

    event.listen(db_session, "after_commit", count)
    try:
        action()
    finally:
        event.remove(db_session, "after_commit", count)
    return len(commits)


def test_upsert_inserts_then_updates_the_same_row(normal_user, db_session):
    q.upsert_user_setting(db_session, normal_user.id, "k1", "a")
    db_session.flush()
    q.upsert_user_setting(db_session, normal_user.id, "k1", "b")
    db_session.flush()
    rows = q.list_user_settings(db_session, normal_user.id, ["k1"])
    assert [(r.setting_key, r.setting_value) for r in rows] == [("k1", "b")]


def test_upsert_stores_booleans_as_lowercase_words_and_other_values_as_str(normal_user, db_session):
    q.upsert_user_setting(db_session, normal_user.id, "flag_on", True)
    q.upsert_user_setting(db_session, normal_user.id, "flag_off", False)
    q.upsert_user_setting(db_session, normal_user.id, "count", 7)
    db_session.flush()
    values = q.user_setting_values(db_session, normal_user.id, ["flag_on", "flag_off", "count"])
    assert values == {"flag_on": "true", "flag_off": "false", "count": "7"}


def test_listing_is_scoped_to_the_user_and_to_the_requested_keys(
    normal_user, admin_user, db_session
):
    q.upsert_user_setting(db_session, normal_user.id, "mine", "1")
    q.upsert_user_setting(db_session, normal_user.id, "other_key", "2")
    q.upsert_user_setting(db_session, admin_user.id, "mine", "3")
    db_session.flush()
    only_mine = q.list_user_settings(db_session, normal_user.id, ["mine"])
    assert [r.setting_value for r in only_mine] == ["1"]
    assert len(q.list_user_settings(db_session, normal_user.id)) == 2


def test_delete_removes_only_the_named_keys_of_that_user(normal_user, admin_user, db_session):
    for user in (normal_user, admin_user):
        q.upsert_user_setting(db_session, user.id, "a", "x")
        q.upsert_user_setting(db_session, user.id, "b", "x")
    db_session.flush()
    assert q.delete_user_settings(db_session, normal_user.id, ["a"]) == 1
    assert [r.setting_key for r in q.list_user_settings(db_session, normal_user.id)] == ["b"]
    assert len(q.list_user_settings(db_session, admin_user.id)) == 2


def test_pointer_cleanup_spares_the_excluded_user(normal_user, admin_user, db_session):
    q.upsert_user_setting(db_session, normal_user.id, "ptr", "5")
    q.upsert_user_setting(db_session, admin_user.id, "ptr", "5")
    db_session.flush()
    assert sorted(q.list_user_ids_holding_value(db_session, "ptr", "5")) == sorted(
        [normal_user.id, admin_user.id]
    )
    q.delete_settings_holding_value(db_session, "ptr", "5", exclude_user_id=normal_user.id)
    assert q.list_user_ids_holding_value(db_session, "ptr", "5") == [normal_user.id]


def test_value_map_skips_empty_values(normal_user, db_session):
    q.upsert_user_setting(db_session, normal_user.id, "empty", "")
    q.upsert_user_setting(db_session, normal_user.id, "full", "v")
    db_session.flush()
    assert q.user_setting_values(db_session, normal_user.id, ["empty", "full"]) == {"full": "v"}


def test_users_by_id_returns_empty_for_no_ids_and_maps_known_ids(normal_user, db_session):
    assert q.users_by_id(db_session, set()) == {}
    assert q.users_by_id(db_session, {normal_user.id})[normal_user.id].id == normal_user.id


def test_no_query_helper_commits(normal_user, db_session):
    def run():
        q.upsert_user_setting(db_session, normal_user.id, "c", "1")
        q.find_user_setting(db_session, normal_user.id, "c")
        q.delete_user_settings(db_session, normal_user.id, ["c"])
        q.delete_settings_holding_value(db_session, "c", "1")

    assert _commits(db_session, run) == 0


def test_a_bulk_upsert_is_one_statement_whether_the_keys_are_new_or_existing(
    normal_user, db_session
):
    from tests.fixtures.query_budget import count_statements

    with count_statements(db_session.connection(), include_app_engine=False) as fresh:
        q.upsert_user_settings(db_session, normal_user.id, {"a": 1, "b": True, "c": "x"})
    with count_statements(db_session.connection(), include_app_engine=False) as again:
        q.upsert_user_settings(db_session, normal_user.id, {"a": 2, "b": False, "c": "y"})

    assert fresh.count == 1 and again.count == 1
    db_session.expire_all()
    values = q.user_setting_values(db_session, normal_user.id, ["a", "b", "c"])
    assert values == {"a": "2", "b": "false", "c": "y"}


def test_a_bulk_upsert_keeps_the_row_and_moves_updated_at(normal_user, db_session):
    q.upsert_user_settings(db_session, normal_user.id, {"keep": "1", "other": "1"})
    db_session.flush()
    first = {
        r.setting_key: (r.uuid, r.created_at, r.updated_at)
        for r in q.list_user_settings(db_session, normal_user.id, ["keep", "other"])
    }
    db_session.expire_all()

    q.upsert_user_settings(db_session, normal_user.id, {"keep": "2"})
    db_session.flush()
    db_session.expire_all()
    rows = {r.setting_key: r for r in q.list_user_settings(db_session, normal_user.id)}

    assert rows["keep"].setting_value == "2" and rows["other"].setting_value == "1"
    assert (rows["keep"].uuid, rows["keep"].created_at) == first["keep"][:2]
    before, after = first["keep"][2], rows["keep"].updated_at
    assert before is not None and after is not None
    assert after >= before
    assert len(rows) == 2, "the second save updated the row instead of adding one"


def test_saving_the_same_key_twice_in_one_transaction_never_violates_the_constraint(
    normal_user, db_session
):
    for value in ("1", "2", "3"):
        q.upsert_user_setting(db_session, normal_user.id, "dup", value)
    db_session.flush()
    db_session.expire_all()
    assert [r.setting_value for r in q.list_user_settings(db_session, normal_user.id, ["dup"])] == [
        "3"
    ]


def test_an_empty_bulk_upsert_issues_no_statement(normal_user, db_session):
    from tests.fixtures.query_budget import count_statements

    with count_statements(db_session.connection(), include_app_engine=False) as log:
        q.upsert_user_settings(db_session, normal_user.id, {})
    assert log.count == 0


def test_bulk_upsert_statements_do_not_grow_with_the_number_of_keys(normal_user, db_session):
    from tests.fixtures.query_budget import count_at_two_sizes

    def call(size: int) -> None:
        q.upsert_user_settings(db_session, normal_user.id, {f"k{size}_{i}": i for i in range(size)})

    def control(size: int) -> None:
        db_session.flush()
        keys = [f"k{size}_{i}" for i in range(size)]
        stored = q.list_user_settings(db_session, normal_user.id, keys)
        assert len(stored) == size, f"control: {len(stored)} rows stored, {size} sent"

    count_at_two_sizes(
        call, db_session.connection(), budget=1, control=control, include_app_engine=False
    )
