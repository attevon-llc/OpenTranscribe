"""Tag name normalization, cleaning and resolution onto one row per tenant.

Covers the pure name functions (exact transformations, shared byte-for-byte with the SPA's
``tagName.ts``) and the resolvers: normalized-exact matching only, one tenant plus the
system vocabulary, the legacy exact-name fallback, creation inside a savepoint, and the
closest-name suggestion that never resolves anything by itself.
"""

from __future__ import annotations

import pytest
from fixtures.tag_recorders import count_commits
from fixtures.tag_world import attach
from fixtures.tag_world import build_org_world
from fixtures.tag_world import make_file
from fixtures.tag_world import make_tag
from fixtures.tag_world import make_user
from fixtures.tag_world import word
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import OpenTranscribeError
from app.models.tag import Tag
from app.services.tags.tag_scope import TagScope
from app.services.tags.tag_service import MAX_TAG_NAME_LENGTH
from app.services.tags.tag_service import InvalidTagNameError
from app.services.tags.tag_service import TagName
from app.services.tags.tag_service import TagResolver
from app.services.tags.tag_service import clean_tag_name
from app.services.tags.tag_service import names_are_similar
from app.services.tags.tag_service import normalize_tag_name
from app.services.tags.tag_service import stored_normalized_name

# ---------------------------------------------------------------------------
# Pure name functions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Foo__Bar--baz  ", "foo bar baz"),
        ("-foo-", "foo"),
        ("a - b", "a b"),
        ("Q3_Earnings-Call", "q3 earnings call"),
        ("tab\tand\nnewline", "tab and newline"),
        ("non\u00a0breaking", "non breaking"),
        ("ÉCOLE", "école"),
        ("C++ / Go 🚀", "c++ / go 🚀"),
        ("\u0130", "i\u0307"),
        ("-", ""),
        ("__", ""),
        (" - _ ", ""),
        ("", ""),
    ],
)
def test_normalize_tag_name_transforms_exactly(raw, expected):
    assert normalize_tag_name(raw) == expected


def test_normalized_form_is_not_length_clamped():
    assert normalize_tag_name("x" * 80) == "x" * 80


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Mixed Case  Name ", "Mixed Case  Name"),
        ("", ""),
        ("a" * 60, "a" * 50),
        ("é" * 60, "é" * 50),
        ("a" * 49 + " tail", "a" * 49),
    ],
)
def test_clean_tag_name_strips_and_clamps_by_characters(raw, expected):
    assert clean_tag_name(raw) == expected


def test_storage_width_and_error_type():
    assert MAX_TAG_NAME_LENGTH == 50
    assert issubclass(InvalidTagNameError, OpenTranscribeError)


def test_stored_normalized_name_prefers_the_stored_value():
    assert stored_normalized_name(Tag(name="Other", normalized_name="kept")) == "kept"
    assert stored_normalized_name(Tag(name="Re-Do", normalized_name=None)) == "re do"
    assert stored_normalized_name(Tag(name="Re_Do", normalized_name="")) == "re do"


@pytest.mark.parametrize(
    ("a", "b", "threshold", "expected"),
    [
        ("Board-Meeting", "board meeting", 0.99, True),
        ("q3-earnings", "q4-earnings", 0.85, True),
        ("q3-earnings", "q4-earnings", 0.95, False),
        ("alpha", "zulu", 0.85, False),
        ("-", "-", 0.0, False),
        ("", "anything", 0.0, False),
    ],
)
def test_names_are_similar(a, b, threshold, expected):
    assert names_are_similar(a, b, threshold) is expected


# ---------------------------------------------------------------------------
# Single resolver
# ---------------------------------------------------------------------------


def _resolver(db, user, organization_id=None):
    return TagResolver(db, TagScope(user.id, organization_id))


def test_a_name_parses_to_its_stored_and_folded_forms():
    name = TagName.parse("  Mixed--Case  Name ")
    assert (name.text, name.form) == ("Mixed--Case  Name", "mixed case name")


@pytest.mark.parametrize("blank", ["", "   ", "-", "__", " - _ ", None])
def test_parsing_a_blank_name_raises(blank):
    with pytest.raises(InvalidTagNameError):
        TagName.parse(blank)


@pytest.mark.parametrize("blank", ["", "   ", "-", "__", " - _ "])
def test_a_blank_name_raises_and_stages_nothing(db_session, normal_user, blank):
    with pytest.raises(InvalidTagNameError):
        _resolver(db_session, normal_user).resolve(blank)
    assert [obj for obj in db_session.new if isinstance(obj, Tag)] == []


def test_variants_resolve_to_the_first_row(db_session, normal_user):
    resolver = _resolver(db_session, normal_user)
    stem = word("Quarterly")
    first = resolver.resolve(f"{stem} Review")
    variants = [
        f"{stem.upper()}_REVIEW",
        f"{stem.lower()}-review",
        f"  {stem}   review ",
        f"{stem}--__Review",
    ]
    resolved = [resolver.resolve(v).id for v in variants]
    assert resolved == [first.id] * len(variants)
    assert first.name == f"{stem} Review"
    assert first.normalized_name == normalize_tag_name(f"{stem} Review")


def test_a_fuzzy_near_match_creates_a_new_row(db_session, normal_user):
    resolver = _resolver(db_session, normal_user)
    stem = word("fz")
    q3 = resolver.resolve(f"{stem}-q3-earnings")
    q4 = resolver.resolve(f"{stem}-q4-earnings")
    assert q4.id != q3.id
    assert q4.name == f"{stem}-q4-earnings"


def test_a_new_row_is_flushed_attributed_and_carries_the_source(db_session, normal_user):
    tag = _resolver(db_session, normal_user).resolve(f"  {word('Src')}  ", source="auto_ai")
    assert tag.id is not None
    assert tag.user_id == normal_user.id
    assert tag.organization_id is None
    assert tag.source == "auto_ai"
    assert tag.name == tag.name.strip()


def test_an_over_long_name_is_stored_clamped_and_reached_from_both_paths(db_session, normal_user):
    resolver = _resolver(db_session, normal_user)
    long_name = word("Long") + "-" + "x" * 70
    single = resolver.resolve(long_name)
    assert single.name == long_name[:50]
    batch = resolver.resolve_all(["", long_name])
    assert [tag.id for tag in batch] == [single.id]


def test_resolution_never_commits(db_session, normal_user, monkeypatch):
    commits = count_commits(monkeypatch, db_session)
    resolver = _resolver(db_session, normal_user)
    resolver.resolve(word("nc"))
    resolver.resolve_all([word("nc"), word("nc")])
    assert commits == []


def test_a_legacy_row_without_normalization_is_found_by_exact_name_and_repaired(
    db_session, normal_user
):
    name = word("Legacy Name")
    legacy = Tag(name=name, user_id=normal_user.id, normalized_name=None, source=None)
    db_session.add(legacy)
    db_session.commit()
    resolver = _resolver(db_session, normal_user)

    found = resolver.resolve(name)
    assert found.id == legacy.id
    assert found.normalized_name == normalize_tag_name(name)

    variant = resolver.resolve(name.upper())
    assert variant.id == legacy.id
    assert (
        db_session.query(Tag).filter(Tag.normalized_name == normalize_tag_name(name)).count() == 1
    )


def test_another_users_same_named_tag_is_never_resolved_onto(db_session, normal_user, other_user):
    name = word("Theirs")
    theirs = make_tag(db_session, name, user_id=other_user.id)
    mine = _resolver(db_session, normal_user).resolve(name)
    assert mine.id != theirs.id
    assert mine.user_id == normal_user.id


def test_an_own_row_beats_a_same_named_system_row(db_session, normal_user):
    name = word("Shared")
    make_tag(db_session, name, user_id=None)
    own = make_tag(db_session, name, user_id=normal_user.id)
    resolved = _resolver(db_session, normal_user).resolve(name.lower())
    assert resolved.id == own.id


def test_a_system_row_is_reused_not_forked(db_session, normal_user):
    system = make_tag(db_session, word("Seeded"), user_id=None)
    resolved = _resolver(db_session, normal_user).resolve(system.name.upper())
    assert resolved.id == system.id
    assert db_session.query(Tag).filter(Tag.normalized_name == system.normalized_name).count() == 1


def test_organization_members_resolve_onto_one_org_row(db_session):
    w = build_org_world(db_session)
    name = word("Roadmap")
    created = _resolver(db_session, w.alice, w.org_a.id).resolve(name)
    reused = _resolver(db_session, w.bob, w.org_a.id).resolve(name.upper())
    personal = _resolver(db_session, w.bob).resolve(name)
    other_org = _resolver(db_session, w.alice, w.org_b.id).resolve(name)

    assert reused.id == created.id
    assert (created.organization_id, created.user_id) == (w.org_a.id, w.alice.id)
    assert personal.id != created.id and personal.organization_id is None
    assert other_org.id not in {created.id, personal.id}
    assert other_org.organization_id == w.org_b.id


def test_the_file_aware_resolver_reuses_the_row_already_on_a_shared_file(
    db_session, normal_user, other_user
):
    name = word("OnFile")
    owners_tag = make_tag(db_session, name, user_id=normal_user.id)
    media_file = make_file(db_session, normal_user)
    attach(db_session, media_file, owners_tag)
    resolver = _resolver(db_session, other_user)

    with_file = resolver.resolve(name, file_id=media_file.id)
    without_file = resolver.resolve(name)
    assert with_file.id == owners_tag.id
    assert without_file.id != owners_tag.id
    assert without_file.user_id == other_user.id


def test_a_lost_creation_race_returns_the_winner_and_keeps_earlier_work(
    db_session, normal_user, monkeypatch
):
    name = word("Raced")
    winner = make_tag(db_session, name, user_id=normal_user.id)
    earlier = Tag(name=word("earlier"), user_id=normal_user.id, normalized_name="earlier pending")
    db_session.add(earlier)
    db_session.flush()

    real_find = TagResolver.find
    misses = iter([True])

    def first_find_misses(self, name):
        if next(misses, False):
            return None
        return real_find(self, name)

    monkeypatch.setattr(TagResolver, "find", first_find_misses)
    resolved = _resolver(db_session, normal_user).resolve(name)

    assert resolved.id == winner.id
    assert db_session.query(Tag).filter(Tag.id == earlier.id).one().name == earlier.name


def test_a_lost_creation_race_reports_that_it_did_not_insert(db_session, normal_user):
    name = word("Late")
    winner = make_tag(db_session, name, user_id=normal_user.id)
    tag, created = _resolver(db_session, normal_user).create(TagName.parse(name), source="manual")
    assert (tag.id, created) == (winner.id, False)


def test_a_lost_race_with_no_visible_winner_re_raises(db_session, normal_user, monkeypatch):
    name = word("Ghost")
    make_tag(db_session, name, user_id=normal_user.id)
    monkeypatch.setattr(TagResolver, "find", lambda self, name: None)
    with pytest.raises(IntegrityError):
        _resolver(db_session, normal_user).resolve(name)


def test_find_returns_none_when_nothing_matches(db_session, normal_user):
    name = word("Absent")
    assert _resolver(db_session, normal_user).find(TagName.parse(name)) is None


# ---------------------------------------------------------------------------
# Closest-name suggestion
# ---------------------------------------------------------------------------


def test_a_suggestion_comes_from_the_callers_own_vocabulary(db_session, normal_user):
    stem = word("sg")
    mine = make_tag(db_session, f"{stem}-q3-earnings", user_id=normal_user.id)
    suggested = _resolver(db_session, normal_user).closest(f"{stem}-q4-earnings")
    assert suggested is not None and suggested.id == mine.id


def test_a_suggestion_never_crosses_into_another_account(db_session, normal_user):
    stem = word("sx")
    stranger = make_user(db_session, "stranger")
    make_tag(db_session, f"{stem}-q3-earnings", user_id=stranger.id)
    assert _resolver(db_session, normal_user).closest(f"{stem}-q4-earnings") is None


def test_a_supplied_candidate_pool_replaces_the_query(db_session, normal_user):
    stem = word("pool")
    make_tag(db_session, f"{stem}-q3-earnings", user_id=normal_user.id)
    pooled = Tag(name=f"{stem}-q3-earnlngs", user_id=normal_user.id)
    resolver = _resolver(db_session, normal_user)
    assert resolver.closest(f"{stem}-q3-earnings", pool=[pooled]) is pooled
    assert resolver.closest(f"{stem}-q3-earnings", pool=[]) is None


def test_a_blank_name_gets_no_suggestion(db_session, normal_user):
    make_tag(db_session, word("any"), user_id=normal_user.id)
    assert _resolver(db_session, normal_user).closest(" - ", threshold=0.0) is None
