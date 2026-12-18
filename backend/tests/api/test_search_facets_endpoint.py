"""``GET /api/search/facets``: collection visibility and the lookup's plan (#1076 SQ-F).

The parameters are the shared filter dependency's: ``tests/unit/search/test_search_filter_params.py``.
"""

from __future__ import annotations

from sqlalchemy import text

from app.models.collection import Collection
from app.services.media_collections.collection_queries import labels_for_ids
from app.services.search.facet_collections import label_collection_buckets


def _collection(db, user, name, **kwargs) -> Collection:
    coll = Collection(name=name, user_id=user.id, **kwargs)
    db.add(coll)
    db.flush()
    return coll


def test_a_collection_the_caller_cannot_see_is_dropped_from_the_facet(
    db_session, normal_user, other_user
) -> None:
    mine = _collection(db_session, normal_user, "mine")
    theirs = _collection(db_session, other_user, "theirs")
    buckets = [{"key": mine.id, "count": 3}, {"key": theirs.id, "count": 9}]

    labelled = label_collection_buckets(db_session, normal_user.id, None, buckets)

    assert labelled == [{"uuid": str(mine.uuid), "name": "mine", "count": 3}]


def test_collection_labels_are_one_primary_key_lookup(db_session, normal_user) -> None:
    coll = _collection(db_session, normal_user, "planned")
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    stmt = db_session.query(Collection.id, Collection.uuid, Collection.name).filter(
        Collection.id.in_([coll.id])
    )
    sql = str(stmt.statement.compile(db_session.get_bind(), compile_kwargs={"literal_binds": True}))
    plan = "\n".join(r[0] for r in db_session.execute(text(f"EXPLAIN {sql}")))

    assert "Seq Scan" not in plan, plan
    assert [r.id for r in labels_for_ids(db_session, [coll.id])] == [coll.id]
