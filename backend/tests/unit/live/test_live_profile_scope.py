"""Which voiceprints a live session may be matched against (issue #69). Real Postgres
(``scripts/test/run-backend-tests.sh --throwaway-db``); the vectors are not read here."""

from __future__ import annotations

import datetime as dt
import uuid as uuid_pkg

import pytest

from app.core.security import get_password_hash
from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.sharing import CollectionShare
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.services.live import profile_scope
from app.services.live import session_queries as q
from app.services.live.profile_scope import ModelPin
from app.services.live.profile_scope import ProfileScope
from app.services.live.tokens import LiveTokenClaims
from app.services.live.tokens import LiveTokenError

pytestmark = pytest.mark.unit

ENGINE = "engine-a"
PIN = ModelPin("wespeaker", "rev-1", "fp32")
STAMP = dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.UTC)


def _user(db) -> User:
    user = User(
        email=f"u_{uuid_pkg.uuid4().hex[:10]}@example.com",
        full_name="U",
        hashed_password=get_password_hash("x" * 12),
        is_active=True,
        role="user",
    )
    db.add(user)
    db.flush()
    return user


def _profile(db, owner: User, *, org: int | None = None, **override) -> SpeakerProfile:
    values = {
        "embedding_count": 2,
        "last_embedding_update": STAMP,
        "voice_state": "ok",
    } | override
    profile = SpeakerProfile(
        uuid=uuid_pkg.uuid4(),
        user_id=owner.id,
        organization_id=org,
        name=f"P-{uuid_pkg.uuid4().hex[:8]}",
        **values,
    )
    db.add(profile)
    db.flush()
    return profile


def _share(db, profile: SpeakerProfile, owner: User, to: User) -> None:
    media = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=owner.id,
        filename="f.mp4",
        title="f",
        storage_path=f"media/test/{uuid_pkg.uuid4()}.mp4",
        content_type="video/mp4",
        file_size=1,
        status="completed",
        upload_time=dt.datetime.now(dt.UTC),
    )
    collection = Collection(user_id=owner.id, name="c", description="")
    db.add_all([media, collection])
    db.flush()
    db.add_all(
        [
            Speaker(
                uuid=uuid_pkg.uuid4(),
                user_id=owner.id,
                media_file_id=media.id,
                name="SPEAKER_00",
                profile_id=profile.id,
                verified=True,
            ),
            CollectionMember(collection_id=collection.id, media_file_id=media.id),
            CollectionShare(
                collection_id=collection.id,
                shared_by_id=owner.id,
                target_type="user",
                target_user_id=to.id,
                permission="viewer",
            ),
        ]
    )
    db.flush()


def _session(db, user: User, *, consent: str | None = None) -> LiveTokenClaims:
    """A live session row of ``user`` and the claims its token would carry."""
    media_file = q.create_live_file(db, user_id=user.id, organization_id=None, title="live")
    if consent is not None:
        media_file.voiceprint_consent = consent
    row = q.create_session(
        db,
        media_file_id=media_file.id,
        user_id=user.id,
        organization_id=None,
        engine_id=ENGINE,
        language="en",
        engine_requested="auto",
        engine_resolved="parakeet",
    )
    db.flush()
    return _claims(row, user)


def _claims(row, user: User, **override) -> LiveTokenClaims:
    values = {
        "sub": str(user.uuid),
        "sid": str(row.uuid),
        "fid": "f",
        "eng": ENGINE,
        "jti": "j",
        "iat": 1,
        "nbf": 1,
        "exp": 61,
        "lang": "en",
        "engs": ("parakeet",),
        "max_s": 600,
        "vp": True,
        "idp": "suggestion_only",
        "txt": "live",
        "fk": f"fk-{user.id}",
    }
    return LiveTokenClaims(**{**values, **override})


def _scope_of(db, claims: LiveTokenClaims) -> ProfileScope:
    """The scope, which these tests expect to exist."""
    scope = profile_scope.scope_for(db, claims)
    assert scope is not None
    return scope


def _uuids(scope) -> set[uuid_pkg.UUID]:
    return {p.uuid for p in scope.profiles}


def test_own_profiles_and_profiles_shared_through_a_collection_are_in(db_session, normal_user):
    other = _user(db_session)
    own = _profile(db_session, normal_user)
    shared = _profile(db_session, other)
    _share(db_session, shared, other, normal_user)

    scope = _scope_of(db_session, _session(db_session, normal_user))

    assert _uuids(scope) == {own.uuid, shared.uuid}


def test_another_users_unshared_profile_is_out(db_session, normal_user):
    other = _user(db_session)
    _profile(db_session, other)
    own = _profile(db_session, normal_user)

    scope = _scope_of(db_session, _session(db_session, normal_user))

    assert _uuids(scope) == {own.uuid}


def test_another_tenants_profile_is_out(db_session, normal_user):
    org = Organization(name=f"scope-{uuid_pkg.uuid4().hex[:8]}")
    db_session.add(org)
    db_session.flush()
    _profile(db_session, normal_user, org=org.id)
    personal = _profile(db_session, normal_user)

    scope = _scope_of(db_session, _session(db_session, normal_user))

    assert _uuids(scope) == {personal.uuid}


def test_a_profile_that_needs_a_sample_is_out(db_session, normal_user):
    _profile(db_session, normal_user, voice_state="needs_sample")
    usable = _profile(db_session, normal_user)

    scope = _scope_of(db_session, _session(db_session, normal_user))

    assert _uuids(scope) == {usable.uuid}


def test_a_profile_whose_every_member_was_dropped_is_out(db_session, normal_user):
    """Members from declined-consent files contribute no voice, so the average is empty."""
    _profile(db_session, normal_user, embedding_count=0, last_embedding_update=None)
    _profile(db_session, normal_user, embedding_count=0)
    usable = _profile(db_session, normal_user)

    scope = _scope_of(db_session, _session(db_session, normal_user))

    assert _uuids(scope) == {usable.uuid}


def test_a_file_the_user_declined_voiceprints_on_gets_no_scope_at_all(db_session, normal_user):
    _profile(db_session, normal_user)

    scope = profile_scope.scope_for(
        db_session, _session(db_session, normal_user, consent="declined")
    )

    assert scope is None


def test_a_token_that_says_no_voiceprints_gets_no_scope(db_session, normal_user):
    _profile(db_session, normal_user)
    claims = _session(db_session, normal_user)

    assert profile_scope.scope_for(db_session, _with(claims, vp=False)) is None


def _with(claims: LiveTokenClaims, **override) -> LiveTokenClaims:
    return LiveTokenClaims(**{**claims.__dict__, **override})


def test_a_session_that_is_over_has_no_scope(db_session, normal_user):
    claims = _session(db_session, normal_user)
    q.mark_ending(db_session, uuid_pkg.UUID(claims.sid), "stop")
    row = q.lock_session_by_uuid(db_session, uuid_pkg.UUID(claims.sid))
    assert row is not None
    q.mark_ended(db_session, row, "stop", STAMP)

    with pytest.raises(LiveTokenError):
        profile_scope.scope_for(db_session, claims)


def test_a_token_of_another_user_is_given_only_that_users_scope(db_session, normal_user):
    """The scope comes from the session row the token names, never from the request."""
    victim = _user(db_session)
    secret = _profile(db_session, victim)
    mine = _profile(db_session, normal_user)

    scope = _scope_of(db_session, _session(db_session, normal_user))

    assert _uuids(scope) == {mine.uuid}
    assert secret.uuid not in _uuids(scope)


def test_the_scope_key_is_equal_for_one_owner_and_differs_between_owners(db_session, normal_user):
    other = _user(db_session)
    first = _scope_of(db_session, _session(db_session, normal_user))
    second = _scope_of(db_session, _session(db_session, normal_user))
    third = _scope_of(db_session, _session(db_session, other))

    assert first.scope_key == second.scope_key != third.scope_key


def test_the_version_is_stable_and_moves_with_the_set_the_rows_and_the_model(
    db_session, normal_user
):
    kept = _profile(db_session, normal_user)
    claims = _session(db_session, normal_user)
    before = profile_scope.scope_version(_scope_of(db_session, claims), PIN)
    again = profile_scope.scope_version(_scope_of(db_session, claims), PIN)

    kept.last_embedding_update = STAMP + dt.timedelta(seconds=1)
    db_session.flush()
    rebuilt = profile_scope.scope_version(_scope_of(db_session, claims), PIN)
    added = _profile(db_session, normal_user)
    grown = profile_scope.scope_version(_scope_of(db_session, claims), PIN)
    added.voice_state = "needs_sample"
    db_session.flush()
    shrunk = profile_scope.scope_version(_scope_of(db_session, claims), PIN)
    new_model = profile_scope.scope_version(
        _scope_of(db_session, claims), ModelPin("wespeaker", "rev-2", "fp32")
    )

    assert before == again and len(before) == 16
    assert len({before, rebuilt, grown}) == 3
    assert shrunk == rebuilt
    assert new_model != shrunk
