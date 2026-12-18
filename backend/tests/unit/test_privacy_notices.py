"""The consent notices: built-in templates, operator overrides, fingerprints (issue #1132, L3).

A consent record is evidence of WHICH words a person agreed to, so the text, its version and its
sha256 must be exactly what was served, an override must win over the shipped text, a version that
a record already names must not be reused for other text, and a stale form must be refused.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from app.core import privacy_defaults as d
from app.services.privacy import notices
from app.services.privacy.notices import NoticeRef
from app.services.system.system_settings_service import set_setting
from tests.fixtures.privacy_switches import upsert_system_setting

pytestmark = pytest.mark.unit

KEYS = d.PRIVACY_NOTICE_KEYS
DISCLAIMER = "Template, not legal advice; counsel to review"


@pytest.mark.parametrize("key", KEYS)
def test_a_built_in_notice_is_a_marked_template_with_no_front_matter(key):
    notice = notices.built_in_notice(key)

    assert notice.key == key
    assert notice.source == "built_in"
    assert notice.version and notice.title and notice.purpose
    assert DISCLAIMER in notice.markdown
    assert not notice.markdown.lstrip().startswith("---")


@pytest.mark.parametrize("key", KEYS)
def test_the_sha256_is_over_the_exact_utf8_bytes_of_the_text_served(key):
    notice = notices.built_in_notice(key)

    assert notice.sha256 == hashlib.sha256(notice.markdown.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("key", KEYS)
def test_every_template_discloses_gender_inference_and_says_nothing_is_trained_on(key):
    text = notices.built_in_notice(key).markdown.lower()

    assert "gender" in text
    assert "train" in text


def test_the_statement_wording_never_claims_consent_was_verified():
    text = notices.built_in_notice(d.NOTICE_UPLOAD_STATEMENT).markdown

    assert "We do not verify it" in text
    assert "consent was verified" not in text.lower()


def test_the_art9_text_asks_for_explicit_consent_and_says_withdrawal_is_as_easy():
    text = notices.built_in_notice(d.NOTICE_EU_ART9_EXPLICIT_CONSENT).markdown

    assert "explicit consent" in text.lower()
    assert "Article 9" in text
    assert "as easily as you" in text


def test_the_us_release_names_purpose_retention_and_no_sale():
    text = notices.built_in_notice(d.NOTICE_US_BIOMETRIC_RELEASE).markdown.lower()

    assert "retention and destruction schedule" in text
    assert "do not sell" in text
    assert "withdraw" in text


def test_an_unknown_key_is_refused():
    with pytest.raises(notices.UnknownNoticeError):
        notices.built_in_notice("nope")


def test_the_defaults_and_the_presets_name_notices_that_exist():
    from app.services.privacy.presets import PRESETS

    named = {d.DEFAULT_PRIVACY_UPLOAD_NOTICE_KEY, d.DEFAULT_PRIVACY_PROFILE_NOTICE_KEY}
    for values in PRESETS.values():
        named |= {
            str(values[d.PRIVACY_UPLOAD_NOTICE_KEY_KEY]),
            str(values[d.PRIVACY_PROFILE_NOTICE_KEY_KEY]),
        }
    assert named <= set(KEYS)


def test_with_no_override_the_effective_notice_is_the_built_in_one(db_session):
    effective = notices.effective_notices(db_session)

    assert [n.key for n in effective] == list(KEYS)
    assert effective == [notices.built_in_notice(k) for k in KEYS]


def test_an_override_replaces_the_text_and_the_version_and_changes_the_fingerprint(db_session):
    key = d.NOTICE_UPLOAD_STATEMENT
    built_in = notices.built_in_notice(key)

    written = notices.set_override(db_session, key, "acme-2", "Our counsel's wording.")

    effective = notices.effective_notice(db_session, key)
    assert effective == written
    assert (effective.source, effective.version) == ("operator", "acme-2")
    assert effective.markdown == "Our counsel's wording."
    assert effective.sha256 != built_in.sha256
    assert effective.title == built_in.title
    by_key = {n.key: n for n in notices.effective_notices(db_session)}
    assert by_key[key] == effective
    # An override of one notice leaves the others alone.
    assert by_key[d.NOTICE_US_BIOMETRIC_RELEASE].source == "built_in"


def test_clearing_an_override_returns_the_built_in_text(db_session):
    key = d.NOTICE_EU_ART9_EXPLICIT_CONSENT
    notices.set_override(db_session, key, "acme-1", "Ours.")

    back = notices.clear_override(db_session, key)

    assert back == notices.built_in_notice(key)
    assert notices.effective_notice(db_session, key) == back


@pytest.mark.parametrize(
    ("version", "markdown"),
    [("", "text"), ("   ", "text"), ("v" * 33, "text"), ("1", "   "), ("1", "x" * 20_001)],
)
def test_an_empty_or_oversized_override_is_refused(db_session, version, markdown):
    with pytest.raises(notices.NoticeInvalidError):
        notices.set_override(db_session, d.NOTICE_UPLOAD_STATEMENT, version, markdown)


def test_an_unreadable_override_falls_back_to_the_built_in_text(db_session):
    key = d.NOTICE_UPLOAD_STATEMENT
    upsert_system_setting(db_session, notices.override_setting_key(key), "{not json")

    assert notices.effective_notice(db_session, key) == notices.built_in_notice(key)


def test_an_override_missing_its_text_falls_back_to_the_built_in_text(db_session):
    key = d.NOTICE_UPLOAD_STATEMENT
    set_setting(db_session, notices.override_setting_key(key), json.dumps({"version": "9"}))

    assert notices.effective_notice(db_session, key) == notices.built_in_notice(key)


def test_require_current_accepts_the_notice_in_force_and_refuses_anything_else(db_session):
    key = d.NOTICE_UPLOAD_STATEMENT
    current = notices.effective_notice(db_session, key)
    ref = NoticeRef(key, current.version, current.sha256)

    assert notices.require_current(db_session, key, ref) == current

    for bad in (
        NoticeRef(key, "999", current.sha256),
        NoticeRef(key, current.version, "0" * 64),
        NoticeRef(d.NOTICE_US_BIOMETRIC_RELEASE, current.version, current.sha256),
    ):
        with pytest.raises(notices.NoticeOutdatedError):
            notices.require_current(db_session, key, bad)


def test_a_form_that_loaded_before_an_override_is_refused_after_it(db_session):
    key = d.NOTICE_UPLOAD_STATEMENT
    seen = notices.effective_notice(db_session, key)
    stale = NoticeRef(key, seen.version, seen.sha256)

    notices.set_override(db_session, key, "acme-7", "New words.")

    with pytest.raises(notices.NoticeOutdatedError):
        notices.require_current(db_session, key, stale)


def test_a_version_already_served_cannot_be_reused_for_other_text(db_session):
    key = d.NOTICE_UPLOAD_STATEMENT
    notices.set_override(db_session, key, "acme-1", "First words.")

    with pytest.raises(notices.NoticeVersionExistsError):
        notices.set_override(db_session, key, "acme-1", "Different words.")

    # The same text under the same version is not a conflict, and a new version is fine.
    assert notices.set_override(db_session, key, "acme-1", "First words.").version == "acme-1"
    assert notices.set_override(db_session, key, "acme-2", "Different words.").version == "acme-2"


def test_clearing_an_override_does_not_free_its_version_numbers(db_session):
    key = d.NOTICE_UPLOAD_STATEMENT
    notices.set_override(db_session, key, "acme-1", "First words.")
    notices.clear_override(db_session, key)

    assert notices.effective_notice(db_session, key) == notices.built_in_notice(key)
    with pytest.raises(notices.NoticeVersionExistsError):
        notices.set_override(db_session, key, "acme-1", "Other words.")


def test_the_shipped_texts_own_version_cannot_be_taken_for_other_text(db_session):
    key = d.NOTICE_US_BIOMETRIC_RELEASE
    built_in = notices.built_in_notice(key)

    with pytest.raises(notices.NoticeVersionExistsError):
        notices.set_override(db_session, key, built_in.version, "Our own words.")
    # Re-serving the shipped text under its own version is fine.
    assert notices.set_override(db_session, key, built_in.version, built_in.markdown)
