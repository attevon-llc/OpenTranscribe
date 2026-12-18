"""Opt-in voiceprint retention: selection and dispatch (``tasks/privacy/voiceprint_retention.py``).

The purge itself (``PurgeScope(kind="files")``) is another branch's interface; here the dispatch
seam is injected, so these tests pin the SELECTION rule and the off/unavailable states.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta

from sqlalchemy import text

from app.core.constants.privacy import PRIVACY_VOICEPRINT_RETENTION_MONTHS_KEY
from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.tasks.privacy import voiceprint_retention as vr

_NOW = datetime(2030, 1, 1, tzinfo=UTC)
_OLD = _NOW - timedelta(days=900)
_RECENT = _NOW - timedelta(days=10)


def _file(db, user, *, uploaded=_OLD, held=False) -> MediaFile:
    f = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=user.id,
        filename="vr.wav",
        storage_path="",
        content_type="audio/wav",
        file_size=1,
        status=FileStatus.COMPLETED,
        legal_hold=held,
    )
    db.add(f)
    db.flush()
    db.execute(
        text("UPDATE media_file SET upload_time = :t WHERE id = :i"), {"t": uploaded, "i": f.id}
    )
    return f


def _profile(db, user, used_at) -> SpeakerProfile:
    p = SpeakerProfile(user_id=user.id, name=f"vr-{uuid_pkg.uuid4().hex[:8]}")
    db.add(p)
    db.flush()
    db.execute(
        text("UPDATE speaker_profile SET last_interaction_at = :t WHERE id = :i"),
        {"t": used_at, "i": p.id},
    )
    return p


def _speaker(db, user, f, profile=None) -> Speaker:
    s = Speaker(
        media_file_id=f.id,
        user_id=user.id,
        name=f"SPEAKER_{uuid_pkg.uuid4().hex[:6]}",
        profile_id=profile.id if profile else None,
    )
    db.add(s)
    db.flush()
    return s


def _always(_db, file_ids):
    return set(file_ids)


def _set_months(db, value: str) -> None:
    from app.services.system.system_settings_service import set_setting

    set_setting(db, PRIVACY_VOICEPRINT_RETENTION_MONTHS_KEY, value)


def _due(db, cutoff) -> set[int]:
    return set(vr.due_file_ids(db, cutoff, limit=10_000, files_with_voiceprints=_always))


def test_off_by_default_and_at_zero(db_session):
    from app.core.constants.privacy import DEFAULT_PRIVACY_VOICEPRINT_RETENTION_MONTHS

    assert DEFAULT_PRIVACY_VOICEPRINT_RETENTION_MONTHS == 0
    _set_months(db_session, "0")
    calls: list[list[int]] = []

    def dispatch(ids: list[int]) -> str:
        calls.append(ids)
        return "never"

    out = vr.run_sweep(db_session, now=_NOW, dispatch=dispatch, scope_supported=lambda: True)
    assert out == {"status": "disabled", "retention_months": 0}
    assert calls == []


def test_without_a_files_scope_nothing_is_dispatched(db_session):
    _set_months(db_session, "24")
    calls: list[list[int]] = []

    def dispatch(ids: list[int]) -> str:
        calls.append(ids)
        return "never"

    out = vr.run_sweep(db_session, now=_NOW, dispatch=dispatch, scope_supported=lambda: False)
    assert out["status"] == "unavailable"
    assert calls == []


def test_the_selection_rule(db_session, normal_user):
    cutoff = vr.cutoff_for(24, _NOW)
    stale, fresh = (
        _profile(db_session, normal_user, _OLD),
        _profile(db_session, normal_user, _RECENT),
    )

    due_unlinked = _file(db_session, normal_user)
    _speaker(db_session, normal_user, due_unlinked)
    due_stale = _file(db_session, normal_user)
    _speaker(db_session, normal_user, due_stale, stale)
    protected = _file(db_session, normal_user)  # one fresh profile protects the whole file
    _speaker(db_session, normal_user, protected, stale)
    _speaker(db_session, normal_user, protected, fresh)
    too_new = _file(db_session, normal_user, uploaded=_RECENT)
    _speaker(db_session, normal_user, too_new, stale)
    held = _file(db_session, normal_user, held=True)
    _speaker(db_session, normal_user, held, stale)
    no_speakers = _file(db_session, normal_user)

    got = _due(db_session, cutoff)
    assert {due_unlinked.id, due_stale.id} <= got
    assert got.isdisjoint({protected.id, too_new.id, held.id, no_speakers.id})


def test_an_unmeasurable_or_already_purged_file_is_skipped(db_session, normal_user):
    cutoff = vr.cutoff_for(24, _NOW)
    f = _file(db_session, normal_user)
    _speaker(db_session, normal_user, f)
    answers: tuple[bool | None, ...] = (False, None)
    for answer in answers:

        def measured(_d: object, ids: list[int], a: bool | None = answer) -> set[int] | None:
            return None if a is None else (set(ids) if a else set())

        got = vr.due_file_ids(db_session, cutoff, limit=10_000, files_with_voiceprints=measured)
        assert f.id not in got


def test_stale_profiles_left_empty_are_listed_not_deleted(db_session, normal_user):
    _set_months(db_session, "24")
    stale = _profile(db_session, normal_user, _OLD)
    f = _file(db_session, normal_user)
    _speaker(db_session, normal_user, f, stale)
    calls: list[list[int]] = []

    def dispatch(ids):
        calls.append(ids)
        return "task-1"

    out = vr.run_sweep(
        db_session,
        now=_NOW,
        dispatch=dispatch,
        files_with_voiceprints=lambda _d, ids: {i for i in ids if i == f.id},
        scope_supported=lambda: True,
    )
    assert out["status"] == "ok" and calls == [[f.id]]
    assert str(stale.uuid) in out["stale_profiles_left_empty"]
    assert db_session.get(SpeakerProfile, stale.id) is not None


def test_the_batch_is_bounded(db_session, normal_user):
    cutoff = vr.cutoff_for(24, _NOW)
    oldest = datetime(2000, 1, 1, tzinfo=UTC)  # ahead of any other file in the candidate order
    files = [_file(db_session, normal_user, uploaded=oldest) for _ in range(3)]
    for f in files:
        _speaker(db_session, normal_user, f)
    ids = {f.id for f in files}
    got = vr.due_file_ids(
        db_session, cutoff, limit=2, files_with_voiceprints=lambda _d, page: set(page) & ids
    )
    assert len(got) == 2 and set(got) <= ids


def test_purged_files_do_not_starve_newer_due_files(db_session, normal_user):
    """A purge keeps speaker rows, so purged files stay candidates; the sweep must still converge.

    Ten files whose voiceprints are already gone sit ahead (older) of three that still have
    them, and the candidate page (limit x factor = 8) is smaller than the purged backlog.
    Reading only the oldest page returned nothing forever; walking the pages finds all three.
    """
    cutoff = vr.cutoff_for(24, _NOW)
    purged = [
        _file(db_session, normal_user, uploaded=datetime(2000, 1, d, tzinfo=UTC))
        for d in range(1, 11)
    ]
    live = [
        _file(db_session, normal_user, uploaded=datetime(2001, 1, d, tzinfo=UTC))
        for d in range(1, 4)
    ]
    for f in purged + live:
        _speaker(db_session, normal_user, f)
    still_indexed = {f.id for f in live}
    purged_ids = {f.id for f in purged}

    remaining = set(still_indexed)
    for _tick in range(4):  # each tick purges what it selects, like the real sweep
        snapshot = frozenset(remaining)

        def indexed(_db, page: list[int], live: frozenset[int] = snapshot) -> set[int]:
            return set(page) & live

        got = vr.due_file_ids(db_session, cutoff, limit=2, files_with_voiceprints=indexed)
        assert set(got) <= still_indexed and not set(got) & purged_ids
        if not got:
            break
        remaining -= set(got)
    assert remaining == set()  # converged: every indexed file was eventually selected


def test_presence_is_one_request_per_page_not_one_per_file(db_session, normal_user, monkeypatch):
    """Nothing is due: the OpenSearch request count must not grow with the candidate files."""
    from app.services.privacy import gdpr_voiceprint_erasure as gve

    cutoff = vr.cutoff_for(24, _NOW)
    requests: list[int] = []

    def fake_existing(doc_ids, *, errors=None):
        requests.append(len(list(doc_ids)))
        return set()  # every voiceprint already purged

    monkeypatch.setattr(gve, "existing_speaker_doc_ids", fake_existing)

    def run(n: int) -> int:
        for _ in range(n):
            _speaker(db_session, normal_user, _file(db_session, normal_user))
        requests.clear()
        got = vr.due_file_ids(db_session, cutoff, limit=10_000)
        assert got == []
        return len(requests)

    small = run(2)
    large = run(12)  # the 2 files from the first run are candidates too
    assert small >= 1 and large == small, (small, large)
