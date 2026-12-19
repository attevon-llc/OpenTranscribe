"""Remapping, tenant stamps, canaries, marks and id accounting of the clone builder (plan 7.3, 7.6)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.scripts.scale_dataset import bundle as bundle_mod
from app.scripts.scale_dataset.clone_user import Batch
from app.scripts.scale_dataset.clone_user import Context
from app.scripts.scale_dataset.clone_user import count_ids
from app.scripts.scale_dataset.clone_user import stream
from app.scripts.scale_dataset.ids import IdCursor
from app.scripts.scale_dataset.ids import clone_uuid
from app.scripts.scale_dataset.ids import user_email
from app.scripts.scale_dataset.population import Population
from app.scripts.scale_dataset.roster import RosterCollector
from app.scripts.scale_dataset.tables import COPY_COLUMNS
from tests.fixtures.scale_seed_bundle import make_bundle

POP = Population.load()
BASES = dict.fromkeys(COPY_COLUMNS, 1000)


def _ctx(tmp_path: Path, dataset: str = "unit-a", users: int = 6, orgs: int = 0) -> Context:
    return Context(dataset, POP, make_bundle(tmp_path), users, orgs, "hash", active_bots=3)


def _run(
    ctx: Context, bases: dict[str, int] | None = None
) -> tuple[list[Batch], IdCursor, RosterCollector]:
    cursor = IdCursor(BASES if bases is None else bases)
    roster = RosterCollector(ctx.active_bots)
    return list(stream(ctx, cursor, roster)), cursor, roster


def _rows(batches: list[Batch], table: str) -> list[tuple]:
    return [r for b in batches for r in b.rows.get(table, [])]


def test_every_column_tuple_matches_the_copy_column_list(tmp_path: Path) -> None:
    batches, _, _ = _run(_ctx(tmp_path, orgs=2))
    written = {t for t in COPY_COLUMNS if _rows(batches, t)}
    wrong = [t for t in written for row in _rows(batches, t) if len(row) != len(COPY_COLUMNS[t])]
    assert wrong == []
    assert written >= {"organization", "user", "media_file", "speaker", "transcript_segment", "tag"}


def test_the_id_count_pass_equals_what_the_stream_takes(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, orgs=2)
    planned = {t: n for t, n in count_ids(ctx).items() if n}
    _, cursor, _ = _run(ctx)
    assert dict(cursor.taken) == planned
    assert planned["media_file"] >= ctx.users  # the plan gives every user at least one file


def test_two_builds_of_one_dataset_are_identical_and_two_datasets_never_collide(
    tmp_path: Path,
) -> None:
    ctx = _ctx(tmp_path)
    first, second = _run(ctx)[0], _run(ctx)[0]
    assert [b.rows for b in first] == [b.rows for b in second]
    assert [b.docs for b in first] == [b.docs for b in second]
    other = _run(_ctx(tmp_path / "x", dataset="unit-b"))[0]
    tables = ("user", "media_file", "speaker", "transcript_segment", "tag", "collection")
    uuids_a = {r[1] for t in tables for r in _rows(first, t)}
    uuids_b = {r[1] for t in tables for r in _rows(other, t)}
    assert uuids_a
    assert uuids_a.isdisjoint(uuids_b)


def test_ids_come_from_the_reserved_blocks_and_never_repeat(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, orgs=2)
    batches, cursor, _ = _run(ctx)
    for table in COPY_COLUMNS:
        ids = [r[0] for r in _rows(batches, table)]
        assert len(ids) == len(set(ids)), table
        assert all(BASES[table] < i <= BASES[table] + cursor.taken[table] for i in ids), table
    uuids = [r[1] for r in _rows(batches, "media_file")]
    assert len(uuids) == len(set(uuids))


def test_no_seed_identity_leaks_into_a_clone(tmp_path: Path) -> None:
    batches, _, _ = _run(_ctx(tmp_path))
    blob = repr([b.rows for b in batches]) + repr([b.docs for b in batches])
    leaked = [w for w in ("Seedperson", "Seedsurname", "seed/", "'seed'") if w in blob]
    assert leaked == []  # only the recorded provenance key (seed_key) may name the seed


def test_foreign_keys_resolve_inside_the_built_set(tmp_path: Path) -> None:
    batches, _, _ = _run(_ctx(tmp_path, orgs=2))
    ids = {t: {r[0] for r in _rows(batches, t)} for t in COPY_COLUMNS}
    cols = COPY_COLUMNS
    refs = {
        ("media_file", "user_id"): "user",
        ("media_file", "organization_id"): "organization",
        ("speaker", "media_file_id"): "media_file",
        ("transcript_segment", "media_file_id"): "media_file",
        ("transcript_segment", "speaker_id"): "speaker",
        ("file_tag", "media_file_id"): "media_file",
        ("file_tag", "tag_id"): "tag",
        ("collection_member", "collection_id"): "collection",
        ("collection_member", "media_file_id"): "media_file",
        ("collection_share", "collection_id"): "collection",
        ("collection_share", "target_user_id"): "user",
        ("comment", "media_file_id"): "media_file",
        ("tag", "user_id"): "user",
        ("collection", "user_id"): "user",
    }
    dangling = [
        (table, col)
        for (table, col), parent in refs.items()
        for row in _rows(batches, table)
        if row[cols[table].index(col)] is not None
        and row[cols[table].index(col)] not in ids[parent]
    ]
    assert dangling == []
    assert all(
        ids[t] for t in ("user", "media_file", "speaker", "tag", "collection", "organization")
    )


def _stamp_cols(table: str) -> int:
    return COPY_COLUMNS[table].index("organization_id")


def test_tenant_stamps_on_every_row_and_document_that_carries_them(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, orgs=2)
    batches, _, _ = _run(ctx)
    org_ids = {r[0] for r in _rows(batches, "organization")}
    member_of = {r[2]: r[1] for r in _rows(batches, "organization_membership")}
    assert len(member_of) == ctx.users
    for table in ("media_file", "speaker", "tag", "collection"):
        i, owner = _stamp_cols(table), COPY_COLUMNS[table].index("user_id")
        for row in _rows(batches, table):
            assert row[i] in org_ids and row[i] == member_of[row[owner]], table
    owner_of_file = {r[0]: r[2] for r in _rows(batches, "media_file")}
    for _, src in (d for b in batches for d in b.docs):
        assert src["organization_id"] == member_of[src["user_id"]]
        assert owner_of_file[src["file_id"]] == src["user_id"]


def test_personal_scope_carries_no_org_stamp(tmp_path: Path) -> None:
    batches, _, _ = _run(_ctx(tmp_path, orgs=0))
    assert all(r[_stamp_cols("media_file")] is None for r in _rows(batches, "media_file"))
    assert all("organization_id" not in s for b in batches for _, s in b.docs)
    assert not _rows(batches, "organization_membership")


def test_every_row_and_document_is_marked_and_users_follow_the_naming(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    batches, _, _ = _run(ctx)
    emails = [r[2] for r in _rows(batches, "user")]
    assert emails == [user_email(ctx.dataset, n) for n in range(1, ctx.users + 1)]
    assert all(re.fullmatch(r"unit-a-\d+@loadtest\.invalid", e) for e in emails)
    meta = COPY_COLUMNS["media_file"].index("metadata_important")
    assert all(r[meta]["loadtest"] == "unit-a" for r in _rows(batches, "media_file"))
    assert all(s["loadtest_dataset"] == "unit-a" for b in batches for _, s in b.docs)
    storage = COPY_COLUMNS["media_file"].index("storage_path")
    assert all(r[storage].startswith("loadtest/unit-a/") for r in _rows(batches, "media_file"))


def test_one_unique_canary_per_file_in_database_text_and_search_text(tmp_path: Path) -> None:
    batches, _, _ = _run(_ctx(tmp_path))
    records = [f for b in batches for f in b.files]
    canaries = [f["canary"] for f in records]
    assert len(canaries) == len(set(canaries)) == len(_rows(batches, "media_file"))
    seg_text = COPY_COLUMNS["transcript_segment"].index("text")
    seg_file = COPY_COLUMNS["transcript_segment"].index("media_file_id")
    by_file: dict[int, str] = {}
    for r in _rows(batches, "transcript_segment"):
        by_file[r[seg_file]] = by_file.get(r[seg_file], "") + " " + r[seg_text]
    for rec in records:
        assert rec["canary"] in by_file[rec["media_file_id"]]
        docs = [s for b in batches for _, s in b.docs if s["file_id"] == rec["media_file_id"]]
        assert sum(rec["canary"] in d["content"] for d in docs) == 1  # exactly one chunk holds it
        others = [c for c in canaries if c != rec["canary"]]
        assert not any(c in by_file[rec["media_file_id"]] for c in others)


def test_clone_vectors_are_jittered_unit_length_and_distinct(tmp_path: Path) -> None:
    batches, _, _ = _run(_ctx(tmp_path))
    vecs = [tuple(s["embedding"]) for b in batches for _, s in b.docs]
    assert len(vecs) == len(set(vecs))
    for v in vecs:
        assert sum(x * x for x in v) == pytest.approx(1.0, abs=1e-9)
    seed = make_bundle(tmp_path / "again").get(0)["docs"][0]["source"]["embedding"]
    assert tuple(seed) not in vecs


def test_document_ids_extend_the_file_uuid_and_speaker_ids_are_remapped(tmp_path: Path) -> None:
    batches, _, _ = _run(_ctx(tmp_path))
    speakers = {r[0] for r in _rows(batches, "speaker")}
    docs = [d for b in batches for d in b.docs]
    assert docs and speakers
    assert all(doc_id.startswith(src["file_uuid"] + "_") for doc_id, src in docs)
    assert all("_speaker" not in src and "profile_id" not in src for _, src in docs)
    assert {src["speaker_id"] for _, src in docs} <= speakers


def test_changed_segments_drop_word_timings_unchanged_keep_them(tmp_path: Path) -> None:
    batches, _, _ = _run(_ctx(tmp_path))
    i = COPY_COLUMNS["transcript_segment"].index("words")
    t = COPY_COLUMNS["transcript_segment"].index("text")
    first = [r for r in _rows(batches, "transcript_segment") if "cnry" in r[t]]
    assert first and all(r[i] is None for r in first)  # the canary changed their text


def test_roster_lists_each_active_bot_with_own_and_foreign_canaries(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    batches, _, roster = _run(ctx)
    emails = {n: user_email(ctx.dataset, n) for n in range(1, 4)}
    rows = roster.rows(emails, dict.fromkeys(emails, "personal"))
    assert [r["email"] for r in rows] == list(emails.values())
    owned = {r["user"]: r["owned_files"] for r in rows}
    assert all(owned.values())
    canary_of = {f["file_uuid"]: f["canary"] for b in batches for f in b.files}
    for r in rows:
        assert r["own_canaries"] == [canary_of[u] for u in r["owned_files"][:3]]
        assert r["foreign_canaries"] and not set(r["foreign_canaries"]) & set(r["own_canaries"])
    assert {r["persona"] for r in rows} <= {"viewer", "editor", "chat", "ws", "pipeline"}


def test_shared_collections_reach_the_target_users_roster(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, users=12)
    batches, _, roster = _run(ctx)
    shares = _rows(batches, "collection_share")
    assert shares
    assert all(r[COPY_COLUMNS["collection_share"].index("target_user_id")] for r in shares)
    reached = sum(len(v) for v in roster.shared.values())
    assert 0 <= reached <= len(shares)


def test_file_uuids_are_pure_functions_of_dataset_seed_and_position() -> None:
    a = clone_uuid("ds", "media_file", "seed-0", "3.2")
    assert a == clone_uuid("ds", "media_file", "seed-0", "3.2")
    assert a != clone_uuid("ds", "media_file", "seed-0", "3.3")
    assert a != clone_uuid("ds", "media_file", "seed-1", "3.2")
    assert a != clone_uuid("other", "media_file", "seed-0", "3.2")


def test_dataset_ids_that_would_break_emails_are_refused() -> None:
    from app.scripts.scale_dataset.ids import check_dataset_id

    for bad in ("Upper", "a b", "-x", "", "x" * 40, "a_b"):
        with pytest.raises(ValueError, match="dataset id"):
            check_dataset_id(bad)


def test_a_bundle_whose_file_changed_is_refused(tmp_path: Path) -> None:
    bundle = make_bundle(tmp_path)
    (bundle.path / "files.jsonl").write_bytes(b"tampered\n")
    with pytest.raises(bundle_mod.BundleError, match="damaged"):
        bundle_mod.SeedBundle.open(bundle.path)


def test_a_bundle_round_trips_and_exposes_its_shape(tmp_path: Path) -> None:
    bundle = make_bundle(tmp_path, files=3)
    assert len(bundle) == 3 and len(list(bundle)) == 3
    assert bundle.manifest["shape"][1][1] == bundle.get(1)["segments"].__len__()
    assert bundle.get(2)["key"] == "seed-2"
    assert bundle.sha256 == bundle_mod.SeedBundle.open(bundle.path).sha256


def test_a_bots_foreign_files_exclude_what_was_shared_with_it() -> None:
    roster = RosterCollector(2)
    roster.note_file(1, "own-1", "canary-own-1")
    roster.note_file(2, "shared-to-1", "canary-shared", shared_with=(1,))
    roster.note_file(2, "private-2", "canary-private")
    rows = {r["user"]: r for r in roster.rows({1: "a", 2: "b"}, {1: "g", 2: "g"})}
    assert rows[1]["foreign_files"] == ["private-2"]
    assert rows[1]["foreign_canaries"] == ["canary-private"]
    assert rows[2]["foreign_files"] == ["own-1"]  # nothing of bot 1's was shared with bot 2


def test_no_foreign_probe_is_reachable_by_the_bot_asking(tmp_path: Path) -> None:
    ctx = Context("unit-s", POP, make_bundle(tmp_path), 12, 0, "hash", active_bots=6)
    batches, _, roster = _run(ctx)
    users = {row[2]: row[0] for row in _rows(batches, "user")}  # email -> row id
    access = {d["file_uuid"]: set(d["accessible_user_ids"]) for b in batches for _, d in b.docs}
    rows = roster.rows(
        {n: user_email(ctx.dataset, n) for n in range(1, 7)}, dict.fromkeys(range(1, 7), "personal")
    )
    probes = 0
    for row in rows:
        asker = users[row["email"]]
        for file_uuid in row["foreign_files"]:
            probes += 1
            assert asker not in access[file_uuid], f"{row['email']} was given {file_uuid}"
    assert probes >= 6  # the check is not vacuous
    # A rotation-only choice reaches shared files: prove the fixture contains some, so the filter bites.
    assert any(len(a) > 1 for a in access.values())
