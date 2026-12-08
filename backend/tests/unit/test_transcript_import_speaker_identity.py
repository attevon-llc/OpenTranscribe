"""An imported speaker name is a person's, and the record says so (issue #1280).

A name that arrives in an uploaded transcript is what the importing person states. Left
unrecorded it reads as "unknown" (NULL), and the privacy policy treats a NULL source as a
person's too, but the record is the only way to tell it from a name a voiceprint wrote, so the
import must write it like every other writer of a speaker's name.
"""

import uuid

import pytest

from app.services.transcript_import import writer
from app.utils.speaker_identity_detail import ORIGIN_CREATED
from app.utils.speaker_identity_source import HUMAN
from tests.fixtures.speaker_cleanup_seams import make_file

pytestmark = pytest.mark.unit


def _speakers(db_session, user, display_names):
    media_file = make_file(db_session, user)
    mapping = writer.get_or_create_speakers(
        db_session,
        ["SPEAKER_00", "SPEAKER_01"],
        media_file,
        user.id,
        lambda label: uuid.uuid5(uuid.NAMESPACE_URL, label),
        display_names=display_names,
    )
    from app.models.speaker import Speaker

    return {s.name: s for s in db_session.query(Speaker).filter(Speaker.id.in_(mapping.values()))}


def test_a_name_the_import_states_is_recorded_as_a_persons(db_session, normal_user):
    speakers = _speakers(db_session, normal_user, {"SPEAKER_00": "Alice Example"})

    named = speakers["SPEAKER_00"]
    assert named.display_name == "Alice Example"
    assert named.identity_source == HUMAN
    assert named.identity_source_user_id == normal_user.id
    assert named.identity_source_detail["origin"] == ORIGIN_CREATED


def test_a_speaker_the_import_does_not_name_has_no_source(db_session, normal_user):
    speakers = _speakers(db_session, normal_user, {"SPEAKER_00": "Alice Example"})

    assert speakers["SPEAKER_01"].display_name is None
    assert speakers["SPEAKER_01"].identity_source is None
