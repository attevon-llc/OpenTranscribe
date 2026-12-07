"""Who is served the audio-masked copy of a recording, and in which state (#1196 phase 2).

The decision reads the REAL policy resolver and the real cached spans, with only the derived
cache replaced by a two-method stand-in (is the copy there, and what is its key).
"""

from __future__ import annotations

import uuid

import pytest

from app.models.media import MediaFile
from app.models.media import TranscriptSegment
from app.models.prompt import UserSetting
from app.services.redaction.config import resolve_effective_config
from app.services.redaction.masked_media import MaskState
from app.services.redaction.masked_media import decide_masked_media
from app.services.system_settings_service import set_setting

pytestmark = pytest.mark.xdist_group("redaction_system_settings")

TEXT = "Damn it, call me."


class _Cache:
    """The two questions the decision asks of ``VideoProcessingService``."""

    def __init__(self, cached: bool = False) -> None:
        self.cached = cached

    def audio_mask_cache_key(self, file_id: int, filename: str, fingerprint: str, ext: str) -> str:
        return f"derived/{file_id}_{filename}_amask_{fingerprint}.{ext}"

    def is_video_cached(self, key: str) -> bool:
        return self.cached


def _file(
    db_session, owner, *, status="completed", redaction_status="done", content_type="video/mp4"
):
    media_file = MediaFile(
        uuid=str(uuid.uuid4()),
        filename=f"amask-{uuid.uuid4().hex[:8]}.mp4",
        storage_path="media/test/amask.mp4",
        content_type=content_type,
        file_size=1024,
        user_id=owner.id,
        status=status,
        redaction_status=redaction_status,
    )
    db_session.add(media_file)
    db_session.commit()
    db_session.refresh(media_file)
    db_session.add(
        TranscriptSegment(
            uuid=str(uuid.uuid4()),
            media_file_id=media_file.id,
            start_time=0.0,
            end_time=3.0,
            text=TEXT,
            redactions=[
                {
                    "char_start": 0,
                    "char_end": 4,
                    "category": "profanity",
                    "entity_type": "PROFANITY",
                    "detector": "wordlist",
                }
            ],
        )
    )
    db_session.commit()
    return media_file


def _prefs(db_session, user, **prefs: str) -> None:
    base = {"redaction_enabled": "true", "redaction_categories": '["profanity"]'}
    for key, value in {**base, **prefs}.items():
        db_session.add(UserSetting(user_id=user.id, setting_key=key, setting_value=value))
    db_session.commit()


def _decide(db_session, user, media_file, *, revealed=None, cached=False):
    cfg = resolve_effective_config(db_session, user.id)
    return decide_masked_media(
        db_session, media_file, cfg, revealed=revealed or set(), service=_Cache(cached)
    )


def test_a_reader_who_did_not_opt_in_gets_the_original(db_session, sample_user):
    media_file = _file(db_session, sample_user)
    _prefs(db_session, sample_user)
    assert _decide(db_session, sample_user, media_file).state == MaskState.NOT_MASKED


def test_an_opted_in_reader_waits_for_the_render_then_gets_the_copy(db_session, sample_user):
    media_file = _file(db_session, sample_user)
    _prefs(db_session, sample_user, redaction_mask_audio="true")
    waiting = _decide(db_session, sample_user, media_file)
    assert waiting.state == MaskState.RENDERING
    assert waiting.plan is not None and waiting.plan.container == "mp4"
    assert waiting.object_key is not None and "_amask_" in waiting.object_key
    ready = _decide(db_session, sample_user, media_file, cached=True)
    assert (ready.state, ready.object_key) == (MaskState.READY, waiting.object_key)


def test_an_audio_file_gets_an_m4a_copy(db_session, sample_user):
    media_file = _file(db_session, sample_user, content_type="audio/mpeg")
    _prefs(db_session, sample_user, redaction_mask_audio="true")
    plan = _decide(db_session, sample_user, media_file).plan
    assert plan is not None and (plan.container, plan.content_type) == ("m4a", "audio/mp4")


def test_a_scan_that_has_not_finished_withholds_the_copy(db_session, sample_user):
    media_file = _file(db_session, sample_user, redaction_status="processing")
    _prefs(db_session, sample_user, redaction_mask_audio="true")
    assert _decide(db_session, sample_user, media_file).state == MaskState.WITHHELD


def test_a_policy_that_masks_nothing_in_this_file_gets_the_original(db_session, sample_user):
    media_file = _file(db_session, sample_user)
    _prefs(db_session, sample_user, redaction_mask_audio="true", redaction_categories='["pii"]')
    assert _decide(db_session, sample_user, media_file).state == MaskState.NOT_MASKED


def test_a_revealed_category_leaves_the_original(db_session, sample_user):
    media_file = _file(db_session, sample_user)
    _prefs(db_session, sample_user, redaction_mask_audio="true")
    decision = _decide(db_session, sample_user, media_file, revealed={"profanity"})
    assert decision.state == MaskState.NOT_MASKED


def test_a_locked_category_is_not_revealed_by_asking(db_session, sample_user):
    media_file = _file(db_session, sample_user)
    set_setting(db_session, "redaction.force_profanity", "true")
    set_setting(db_session, "redaction.force_mask_audio", "true")
    db_session.commit()
    decision = _decide(db_session, sample_user, media_file, revealed={"profanity"})
    assert decision.state == MaskState.RENDERING and decision.forced


def test_the_admin_floor_masks_the_audio_of_a_reader_who_did_not_ask(db_session, sample_user):
    media_file = _file(db_session, sample_user)
    set_setting(db_session, "redaction.force_profanity", "true")
    set_setting(db_session, "redaction.force_mask_audio", "true")
    db_session.commit()
    decision = _decide(db_session, sample_user, media_file)
    assert (decision.state, decision.forced) == (MaskState.RENDERING, True)


def test_a_file_that_is_not_transcribed_yet_is_not_masked(db_session, sample_user):
    media_file = _file(db_session, sample_user, status="processing")
    _prefs(db_session, sample_user, redaction_mask_audio="true")
    assert _decide(db_session, sample_user, media_file).state == MaskState.NOT_MASKED


def test_the_style_changes_the_copy_but_not_who_gets_it(db_session, sample_user):
    media_file = _file(db_session, sample_user)
    _prefs(db_session, sample_user, redaction_mask_audio="true", redaction_audio_mask_style="tone")
    plan = _decide(db_session, sample_user, media_file).plan
    assert plan is not None and plan.style == "tone"
