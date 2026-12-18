"""Who may send a control call (issue #69): the live token against the session row. Real Postgres
(``scripts/test/run-backend-tests.sh --throwaway-db``)."""

from __future__ import annotations

import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.internal_rpc import auth
from app.internal_rpc.servicer import ENDED_OK_STATES
from app.services.live import session_queries as q
from app.services.live import tokens
from app.services.live.tokens import LiveTokenClaims
from app.services.live.tokens import LiveTokenError

pytestmark = pytest.mark.unit

ENGINE = "engine-a"


@pytest.fixture
def signing(tmp_path, monkeypatch):
    path = tmp_path / "live.key.pem"
    path.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setenv(tokens.KEY_FILE_ENV, str(path))
    monkeypatch.setattr(tokens, "_cached", None)
    return tokens.signing_key()


def _row(db, user, state: str):
    media_file = q.create_live_file(db, user_id=user.id, organization_id=None, title="live")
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
    row.state = state
    db.flush()
    return row


def _token(row) -> str:
    now = int(time.time())
    return tokens.mint_live_token(
        LiveTokenClaims(
            sub="u",
            sid=str(row.uuid),
            fid="f",
            eng=ENGINE,
            jti="j",
            iat=now,
            nbf=now,
            exp=now + 60,
            lang="en",
            engs=("parakeet",),
            max_s=600,
            vp=False,
            idp="suggestion_only",
            txt="live",
            fk="ab" * 16,
        )  # fmt: skip
    )


def test_a_token_of_an_ended_session_is_refused_for_a_heartbeat(signing, db_session, normal_user):
    row = _row(db_session, normal_user, "ended")

    with pytest.raises(LiveTokenError):
        auth.require_session(db_session, _token(row), ENGINE)


def test_session_ended_may_repeat_after_the_session_ended(signing, db_session, normal_user):
    row = _row(db_session, normal_user, "ended")

    claims = auth.require_session(db_session, _token(row), ENGINE, ENDED_OK_STATES)

    assert claims.sid == str(row.uuid)


@pytest.mark.parametrize("state", ["abandoned", "recovered"])
def test_session_ended_is_refused_for_a_session_the_sweeper_closed(
    signing, db_session, normal_user, state
):
    row = _row(db_session, normal_user, state)

    with pytest.raises(LiveTokenError):
        auth.require_session(db_session, _token(row), ENGINE, ENDED_OK_STATES)


def test_a_token_for_another_engine_is_refused(signing, db_session, normal_user):
    row = _row(db_session, normal_user, "open")

    with pytest.raises(LiveTokenError):
        auth.require_session(db_session, _token(row), "engine-b")
