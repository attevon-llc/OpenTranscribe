"""Functional tests for the retry + garbage-cleanup admin settings (``admin.py``).

``GET``/``PUT /api/admin/settings/retry-config`` and
``GET``/``PUT /api/admin/settings/garbage-cleanup`` had **no functional
coverage** — no test in the tree issued a request to any of the four. They are
DB-backed ``SystemSettings`` with coded defaults, and both feed the transcription
pipeline rather than a display: ``retry_limit_enabled``/``max_retries`` decide
whether a failing file is retried forever, and ``max_word_length`` decides which
transcript words get replaced as garbage.

The invariants pinned here:

* the tier is ``admin``; a plain user gets 403 and an anonymous caller 401;
* the coded defaults are what an unconfigured deployment reports;
* a partial patch writes only the field it names — the other survives;
* out-of-range values are refused **and not persisted** (a stored
  ``max_word_length`` of 0 would replace every word in every transcript).
"""

from __future__ import annotations

import pytest
from fastapi import status

from app.models.system_settings import SystemSettings
from app.services.system import system_settings_service as sss

RETRY = "/api/admin/settings/retry-config"
GARBAGE = "/api/admin/settings/garbage-cleanup"

_KEYS = [
    "transcription.max_retries",
    "transcription.retry_limit_enabled",
    "transcription.garbage_cleanup_enabled",
    "transcription.max_word_length",
    "transcription.fair_share_threshold",
]


@pytest.fixture
def clean_transcription_settings(db_session):
    """Remove ambient rows for these four keys so coded defaults are observable.

    The dev stack can carry admin overrides from manual testing; the deletion
    happens inside the test's savepoint and rolls back at teardown.
    """
    db_session.query(SystemSettings).filter(SystemSettings.key.in_(_KEYS)).delete(
        synchronize_session=False
    )
    db_session.commit()
    return db_session


# ---------------------------------------------------------------------------
# Privilege tier
# ---------------------------------------------------------------------------
_ROUTES = [
    ("GET", RETRY, None),
    ("PUT", RETRY, {"max_retries": 5}),
    ("GET", GARBAGE, None),
    ("PUT", GARBAGE, {"max_word_length": 60}),
]


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
def test_a_plain_user_is_refused_on_every_route(client, user_token_headers, method, path, body):
    """These are deployment-wide pipeline settings, not per-user preferences.

    Catches the dependency being relaxed to ``get_current_active_user``: any
    account could disable the retry limit deployment-wide, which turns one
    permanently failing file into an unbounded GPU-worker retry loop.
    """
    response = client.request(method, path, headers=user_token_headers, json=body)
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES)
def test_every_route_requires_authentication(client, method, path, body):
    response = client.request(method, path, json=body)
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------------
# Retry config
# ---------------------------------------------------------------------------
def test_retry_get_returns_the_coded_defaults(
    client, admin_token_headers, clean_transcription_settings
):
    """An unconfigured deployment enforces a bounded retry count.

    Catches ``retry_limit_enabled``'s default flipping to False, which would make
    a file that fails deterministically requeue forever and occupy the single GPU
    worker indefinitely.
    """
    response = client.get(RETRY, headers=admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["max_retries"] == 3
    assert body["retry_limit_enabled"] is True


def test_retry_put_writes_only_the_named_field(
    client, admin_token_headers, clean_transcription_settings
):
    """Patching the count must not silently switch enforcement off.

    Catches ``None`` being written through for the unmentioned field — the UI
    submits one control at a time, so a write-through would disable the limit as a
    side effect of raising the count.
    """
    response = client.put(RETRY, headers=admin_token_headers, json={"max_retries": 7})
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["max_retries"] == 7
    assert body["retry_limit_enabled"] is True

    reread = client.get(RETRY, headers=admin_token_headers)
    assert reread.status_code == status.HTTP_200_OK
    assert reread.json()["max_retries"] == 7


def test_retry_put_can_disable_the_limit(client, admin_token_headers, clean_transcription_settings):
    """The control for the test above: the flag really is settable.

    Without it, a handler that ignored ``retry_limit_enabled`` entirely would pass
    the "unchanged" assertion above.
    """
    response = client.put(RETRY, headers=admin_token_headers, json={"retry_limit_enabled": False})
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["retry_limit_enabled"] is False
    assert response.json()["max_retries"] == 3


@pytest.mark.parametrize("value", [-1, 100])
def test_retry_put_out_of_range_is_a_422_and_is_not_persisted(
    client, admin_token_headers, clean_transcription_settings, db_session, value
):
    """``RetryConfigUpdate`` bounds ``max_retries`` to 0-99, so nothing is written."""
    response = client.put(RETRY, headers=admin_token_headers, json={"max_retries": value})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert sss.get_retry_config(db_session)["max_retries"] == 3


def test_retry_zero_means_unlimited_and_is_accepted(
    client, admin_token_headers, clean_transcription_settings
):
    """Zero is the documented "unlimited" sentinel, not an out-of-range value.

    Catches a bound tightened to ``> 0``: the only way to express "never give up"
    would disappear, and the validator's own message would then contradict itself.
    """
    response = client.put(RETRY, headers=admin_token_headers, json={"max_retries": 0})
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["max_retries"] == 0


def test_retry_zero_actually_means_unlimited_when_checked(
    client, admin_token_headers, db_session, clean_transcription_settings
):
    """The write-path test above only proves the sentinel round-trips through
    the API. It does NOT exercise `should_retry_file`, the function every retry
    entry point (files/management.py, user_files.py, tasks.py,
    task_recovery_service.py) actually calls -- and that function used to
    compute `retry_count < 0`, which is never true, so `max_retries=0` gave
    every file ZERO retries instead of the documented unlimited. Call it
    directly, at several retry_count values, so a regression here can't hide
    behind a mocked or stubbed retry entry point.
    """
    response = client.put(RETRY, headers=admin_token_headers, json={"max_retries": 0})
    assert response.status_code == status.HTTP_200_OK

    for retry_count in (0, 1, 50, 10_000):
        assert sss.should_retry_file(db_session, retry_count) is True, (
            f"max_retries=0 must mean unlimited, but retry_count={retry_count} was refused"
        )


def test_retry_nonzero_ceiling_still_enforced(
    client, admin_token_headers, db_session, clean_transcription_settings
):
    """Control: a real (non-zero) ceiling still behaves as a ceiling, so the
    max_retries==0 special case above doesn't swallow the normal path too."""
    response = client.put(RETRY, headers=admin_token_headers, json={"max_retries": 3})
    assert response.status_code == status.HTTP_200_OK

    assert sss.should_retry_file(db_session, 2) is True
    assert sss.should_retry_file(db_session, 3) is False
    assert sss.should_retry_file(db_session, 4) is False


# ---------------------------------------------------------------------------
# Garbage cleanup
# ---------------------------------------------------------------------------
def test_garbage_get_returns_the_coded_defaults(
    client, admin_token_headers, clean_transcription_settings
):
    response = client.get(GARBAGE, headers=admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["garbage_cleanup_enabled"] is True
    assert body["max_word_length"] == 50


def test_garbage_put_writes_only_the_named_field(
    client, admin_token_headers, clean_transcription_settings
):
    response = client.put(GARBAGE, headers=admin_token_headers, json={"max_word_length": 120})
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["max_word_length"] == 120
    assert body["garbage_cleanup_enabled"] is True

    reread = client.get(GARBAGE, headers=admin_token_headers)
    assert reread.status_code == status.HTTP_200_OK
    assert reread.json()["max_word_length"] == 120


def test_garbage_put_can_disable_cleanup(client, admin_token_headers, clean_transcription_settings):
    """The control for the test above: the flag really is settable."""
    response = client.put(
        GARBAGE, headers=admin_token_headers, json={"garbage_cleanup_enabled": False}
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["garbage_cleanup_enabled"] is False
    assert response.json()["max_word_length"] == 50


@pytest.mark.parametrize("value", [0, 19, 201])
def test_garbage_put_out_of_range_is_a_422_and_is_not_persisted(
    client, admin_token_headers, clean_transcription_settings, db_session, value
):
    """The 20-200 band is enforced at the wire.

    ``0`` is the destructive case: the threshold is "words longer than this are
    replaced", so a stored zero would blank out every word of every transcript
    produced afterwards. The non-persistence assertion catches validation moving
    to *after* the write.
    """
    response = client.put(GARBAGE, headers=admin_token_headers, json={"max_word_length": value})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert sss.get_garbage_cleanup_config(db_session)["max_word_length"] == 50


# ---------------------------------------------------------------------------
# Fair sharing (transcription.fair_share_threshold), on the same retry-config pair
# ---------------------------------------------------------------------------
def test_fair_share_threshold_defaults_on_and_is_settable_alone(
    client, admin_token_headers, clean_transcription_settings, db_session
):
    """The Settings card reads and writes the threshold through this endpoint.

    The written value is the one dispatch reads (``transcription_fairness``), and
    writing it leaves the retry fields alone.
    """
    from app.services.transcription.transcription_fairness import fair_share_threshold

    assert client.get(RETRY, headers=admin_token_headers).json()["fair_share_threshold"] == 5

    response = client.put(RETRY, headers=admin_token_headers, json={"fair_share_threshold": 12})
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["fair_share_threshold"] == 12
    assert body["max_retries"] == 3
    assert body["retry_limit_enabled"] is True
    assert fair_share_threshold(db_session) == 12


@pytest.mark.parametrize("value", [-1, 1001])
def test_fair_share_threshold_out_of_range_is_a_422_and_is_not_persisted(
    client, admin_token_headers, clean_transcription_settings, db_session, value
):
    response = client.put(RETRY, headers=admin_token_headers, json={"fair_share_threshold": value})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert sss.get_retry_config(db_session)["fair_share_threshold"] == 5
