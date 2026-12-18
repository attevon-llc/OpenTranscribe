"""Behaviour, plans and statement counts of the hold reads (``hold_guard_queries``, ``content_hold_queries``)."""

from __future__ import annotations

import pytest
from app_plan import capture
from sqlalchemy import select

from app.models.content_hold import ContentHold
from app.models.media import MediaFile
from app.services.holds import content_hold_queries as chq
from app.services.holds import hold_guard_queries as hgq
from app.services.holds.content_hold_records import hold_records
from app.services.holds.content_hold_records import tenants_of
from tests.unit.governance._world import Collection
from tests.unit.governance._world import CollectionMember
from tests.unit.governance._world import hold_file
from tests.unit.governance._world import make_file
from tests.unit.governance._world import make_org
from tests.unit.governance._world import make_user
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


@pytest.fixture
def world(db_session):
    owner = make_user(db_session, "hq_owner")
    org = make_org(db_session, "hq")
    files = [make_file(db_session, owner, org.id) for _ in range(3)]
    holds = [hold_file(db_session, org, f) for f in files]
    collection = Collection(name="hq-collection", user_id=owner.id, organization_id=org.id)
    db_session.add(collection)
    db_session.commit()
    db_session.add(CollectionMember(collection_id=collection.id, media_file_id=files[0].id))
    db_session.commit()
    return owner, org, files, holds, collection


def test_the_guard_reads_name_the_held_files_and_their_holds(db_session, world):
    _, _, files, holds, _ = world
    ids = [f.id for f in files]

    assert hgq.platform_flagged_ids(db_session, ids) == set()
    rows = hgq.active_hold_rows(db_session, ids)
    assert [(r[0], r[1]) for r in rows] == [
        (f.id, str(h.uuid)) for f, h in zip(files, holds, strict=True)
    ]
    assert set(hgq.file_statuses(db_session, ids)) == set(ids)


def test_the_guard_reads_are_served_by_indexes(db_session, world):
    _, _, files, _, _ = world
    ids = [f.id for f in files]

    assert_indexed(
        db_session, capture(db_session, lambda: hgq.platform_flagged_ids(db_session, ids))
    )
    assert_indexed(db_session, capture(db_session, lambda: hgq.active_hold_rows(db_session, ids)))
    assert_indexed(db_session, capture(db_session, lambda: hgq.file_statuses(db_session, ids)))


def test_the_record_reads_find_counts_files_and_tenants(db_session, world):
    owner, org, files, holds, collection = world
    hold_ids = [h.id for h in holds]

    assert chq.file_counts(db_session, hold_ids) == {h.id: 1 for h in holds}
    assert chq.organization_uuids(db_session, [org.id]) == {org.id: org.uuid}
    listed = chq.covered_files_by_hold(db_session, hold_ids)
    assert {k: [f.id for f in v] for k, v in listed.items()} == {
        h.id: [f.id] for h, f in zip(holds, files, strict=True)
    }
    assert chq.account_labels(db_session, {owner.id}) == {owner.id: owner.full_name}
    assert chq.find_platform_hold(db_session, holds[0].uuid) is None
    assert [f.id for f in chq.files_by_uuid(db_session, [files[0].uuid])] == [files[0].id]
    found = chq.collection_by_uuid(db_session, collection.uuid)
    assert found is not None
    assert found.id == collection.id
    assert set(chq.tenant_ids_of_files(db_session, hold_ids)) == {org.id}
    assert [f.id for f in chq.collection_member_files(db_session, collection.id)] == [files[0].id]
    assert chq.covered_file_ids(db_session, holds[0].id) == [files[0].id]
    assert {f.id for f in chq.files_by_ids(db_session, [f.id for f in files])} == {
        f.id for f in files
    }
    assert chq.file_uuids_by_ids(db_session, [files[0].id]) == [str(files[0].uuid)]


def test_the_record_reads_are_served_by_indexes(db_session, world):
    owner, org, files, holds, collection = world
    hold_ids = [h.id for h in holds]
    fids = [f.id for f in files]

    for call in (
        lambda: chq.file_counts(db_session, hold_ids),
        lambda: chq.organization_uuids(db_session, [org.id]),
        lambda: chq.covered_files_by_hold(db_session, hold_ids),
        lambda: chq.account_labels(db_session, {owner.id}),
        lambda: chq.find_platform_hold(db_session, holds[0].uuid),
        lambda: chq.files_by_uuid(db_session, [files[0].uuid]),
        lambda: chq.collection_by_uuid(db_session, collection.uuid),
        lambda: chq.tenant_ids_of_files(db_session, hold_ids),
        lambda: chq.collection_member_files(db_session, collection.id),
        lambda: chq.covered_file_ids(db_session, holds[0].id),
        lambda: chq.files_by_ids(db_session, fids),
        lambda: chq.file_uuids_by_ids(db_session, fids),
    ):
        assert_indexed(db_session, capture(db_session, call))


def test_the_held_id_subquery_is_served_by_indexes(db_session, world):
    _, _, files, _, _ = world

    def call():
        return db_session.scalars(
            MediaFile.__table__.select().where(MediaFile.id.in_(hgq.held_file_ids()))
        ).all()

    assert_indexed(db_session, capture(db_session, call))


def test_the_embeddable_predicates_split_the_files_the_same_way(db_session, world):
    _, _, files, _, _ = world
    free = make_file(db_session, make_user(db_session, "hq_free"))
    scope = MediaFile.id.in_([*(f.id for f in files), free.id])

    held = set(
        db_session.scalars(select(MediaFile.id).where(MediaFile.id.in_(hgq.held_file_ids())))
    )
    unheld = set(
        db_session.scalars(select(MediaFile.id).where(MediaFile.id.in_(hgq.unheld_file_ids())))
    )
    counted = db_session.scalar(select(hgq.held_count_in(scope)))

    assert {f.id for f in files} <= held
    assert free.id in unheld
    assert not held & {free.id}
    assert counted == len(files)
    assert_indexed(
        db_session,
        capture(
            db_session,
            lambda: db_session.scalar(
                select(hgq.held_count_in(MediaFile.id.in_([f.id for f in files])))
            ),
        ),
    )


def test_a_listing_with_files_costs_the_same_statements_for_one_hold_or_three(db_session, world):
    _, _, _, holds, _ = world
    loaded = list(
        db_session.scalars(
            select(ContentHold)
            .where(ContentHold.id.in_([h.id for h in holds]))
            .order_by(ContentHold.id)
        )
    )

    one = capture(db_session, lambda: hold_records(db_session, loaded[:1], {}, with_files=True))
    three = capture(db_session, lambda: hold_records(db_session, loaded, {}, with_files=True))

    assert len(one) == len(three)
    assert len(tenants_of(db_session, holds)) == 1
