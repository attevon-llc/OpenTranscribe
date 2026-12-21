"""The live session token and its control-plane check (plan section 3.3). Needs Postgres for the
last group only (the session row is the authority on liveness).

The refusal tests mirror RFC 8725: exactly ``alg: EdDSA`` and ``typ: ot-live+jwt`` are accepted,
``none`` and a symmetric algorithm keyed with the public key's bytes are not.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from joserfc import jwt

from app.services.live import session_queries as q
from app.services.live import tokens
from app.services.live.tokens import LiveSigningKey
from app.services.live.tokens import LiveTokenClaims
from app.services.live.tokens import LiveTokenError

pytestmark = pytest.mark.unit


def _pem(key: Ed25519PrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _public_der(key: Ed25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


@pytest.fixture
def private_key() -> Ed25519PrivateKey:
    return Ed25519PrivateKey.generate()


@pytest.fixture
def signing(private_key, tmp_path, monkeypatch) -> LiveSigningKey:
    path = tmp_path / "live.key.pem"
    path.write_bytes(_pem(private_key))
    monkeypatch.setenv(tokens.KEY_FILE_ENV, str(path))
    monkeypatch.setattr(tokens, "_cached", None)
    return tokens.signing_key()


def _claims(**override) -> LiveTokenClaims:
    now = int(time.time())
    values = {
        "sub": "u-1",
        "sid": "0190c9a2-0000-7000-8000-0000000000aa",
        "fid": "f-1",
        "eng": "engine-a",
        "org": "o-1",
        "jti": "j-1",
        "iat": now,
        "nbf": now,
        "exp": now + 60,
        "lang": "en",
        "engs": ("parakeet", "whisper"),
        "max_s": 7200,
        "vp": True,
        "idp": "name_unconfirmed",
        "txt": "live",
        "fk": "ab" * 16,
    }
    return LiveTokenClaims(**{**values, **override})


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def test_the_header_and_every_claim_of_section_3_3_are_present(signing):
    token = tokens.mint_live_token(_claims())

    decoded = jwt.decode(token, signing.key, algorithms=["EdDSA"])
    assert decoded.header == {"alg": "EdDSA", "kid": signing.kid, "typ": "ot-live+jwt"}
    assert set(decoded.claims) == {
        "iss",
        "aud",
        "sub",
        "sid",
        "fid",
        "eng",
        "org",
        "jti",
        "iat",
        "nbf",
        "exp",
        "lang",
        "engs",
        "max_s",
        "vp",
        "idp",
        "txt",
        "fk",
    }
    assert decoded.claims["iss"] == "opentranscribe-api"
    assert decoded.claims["aud"] == "ot-engine-live"
    assert decoded.claims["exp"] - decoded.claims["iat"] <= 60


def test_org_is_absent_for_personal_scope(signing):
    payload = jwt.decode(
        tokens.mint_live_token(_claims(org=None)), signing.key, algorithms=["EdDSA"]
    ).claims

    assert "org" not in payload


def test_the_kid_is_the_first_16_hex_of_the_sha256_of_the_public_der(signing, private_key):
    assert signing.kid == hashlib.sha256(_public_der(private_key)).hexdigest()[:16]


def test_a_token_that_lives_longer_than_60_seconds_is_not_minted(signing):
    now = int(time.time())

    with pytest.raises(LiveTokenError):
        tokens.mint_live_token(_claims(iat=now, exp=now + 61))


def test_the_claims_round_trip(signing):
    claims = _claims()

    assert tokens.decode_live_token(tokens.mint_live_token(claims)) == claims


def test_the_chosen_whisper_model_rides_in_wm_and_is_absent_when_none(signing):
    named = _claims(wm="whisper-small")
    payload = jwt.decode(tokens.mint_live_token(named), signing.key, algorithms=["EdDSA"]).claims

    assert payload["wm"] == "whisper-small"
    assert tokens.decode_live_token(tokens.mint_live_token(named)) == named
    unnamed = jwt.decode(
        tokens.mint_live_token(_claims()), signing.key, algorithms=["EdDSA"]
    ).claims
    assert "wm" not in unnamed


def test_a_parakeet_deployment_names_its_model_in_pm_even_the_engines_default(signing):
    for pm in ("parakeet-tdt-0_6b-v2", ""):
        claims = _claims(pm=pm)
        payload = jwt.decode(tokens.mint_live_token(claims), signing.key, algorithms=["EdDSA"])
        assert payload.claims["pm"] == pm
        assert tokens.decode_live_token(tokens.mint_live_token(claims)) == claims
    unnamed = jwt.decode(tokens.mint_live_token(_claims()), signing.key, algorithms=["EdDSA"])
    assert "pm" not in unnamed.claims


def test_an_expired_token_still_decodes_because_exp_bounds_only_the_connect(signing):
    past = int(time.time()) - 3600
    token = tokens.mint_live_token(_claims(iat=past, nbf=past, exp=past + 60))

    assert tokens.decode_live_token(token).sid == _claims().sid


def _forge(signing, *, header=None, claims=None, key=None, algorithms=("EdDSA",)) -> str:
    header = header or {"alg": "EdDSA", "kid": signing.kid, "typ": "ot-live+jwt"}
    payload = {**_claims().to_payload(), **(claims or {})}
    return jwt.encode(header, payload, key or signing.key, algorithms=list(algorithms))


def test_alg_none_is_refused(signing):
    header = _b64(json.dumps({"alg": "none", "typ": "ot-live+jwt", "kid": signing.kid}).encode())
    body = _b64(json.dumps(_claims().to_payload()).encode())

    with pytest.raises(LiveTokenError):
        tokens.decode_live_token(f"{header}.{body}.")


def test_a_symmetric_token_keyed_with_the_public_key_bytes_is_refused(signing, private_key):
    header = _b64(json.dumps({"alg": "HS256", "kid": signing.kid, "typ": "ot-live+jwt"}).encode())
    body = _b64(json.dumps(_claims().to_payload()).encode())
    mac = hmac.new(_public_der(private_key), f"{header}.{body}".encode(), hashlib.sha256).digest()

    with pytest.raises(LiveTokenError):
        tokens.decode_live_token(f"{header}.{body}.{_b64(mac)}")


@pytest.mark.parametrize(
    ("header_typ", "claims"),
    [
        ("JWT", {}),
        ("ot-live+jwt", {"aud": "someone-else"}),
        ("ot-live+jwt", {"iss": "someone-else"}),
    ],
    ids=["wrong-typ", "wrong-aud", "wrong-iss"],
)
def test_wrong_typ_aud_or_iss_is_refused(signing, header_typ, claims):
    token = _forge(
        signing, header={"alg": "EdDSA", "kid": signing.kid, "typ": header_typ}, claims=claims
    )

    with pytest.raises(LiveTokenError):
        tokens.decode_live_token(token)


def test_a_token_signed_by_another_key_is_refused(signing):
    from joserfc.jwk import OKPKey

    other = OKPKey.generate_key("Ed25519")
    forged = _forge(signing, key=other)

    with pytest.raises(LiveTokenError):
        tokens.decode_live_token(forged)


def test_an_unknown_kid_is_refused(signing):
    token = _forge(signing, header={"alg": "EdDSA", "kid": "0" * 16, "typ": "ot-live+jwt"})

    with pytest.raises(LiveTokenError):
        tokens.decode_live_token(token)


def test_a_missing_key_file_is_an_error_that_names_the_variable_only(monkeypatch, tmp_path):
    monkeypatch.setenv(tokens.KEY_FILE_ENV, str(tmp_path / "absent.pem"))
    monkeypatch.setattr(tokens, "_cached", None)

    with pytest.raises(LiveTokenError, match=tokens.KEY_FILE_ENV):
        tokens.signing_key()


# --- the control-plane check: the session row, not the clock, is the authority -------------


def _session(db, user, *, state: str, engine_id: str = "engine-a"):
    media_file = q.create_live_file(db, user_id=user.id, organization_id=None, title="live")
    row = q.create_session(
        db,
        media_file_id=media_file.id,
        user_id=user.id,
        organization_id=None,
        engine_id=engine_id,
        language="en",
        engine_requested="auto",
        engine_resolved="parakeet",
    )
    row.state = state
    db.flush()
    return row


def _expired_token_for(row) -> str:
    past = int(time.time()) - 3600
    return tokens.mint_live_token(
        _claims(sid=str(row.uuid), eng=row.engine_id, iat=past, nbf=past, exp=past + 60)
    )


@pytest.mark.parametrize("state", ["minted", "open", "ending"])
def test_control_accepts_an_expired_token_of_a_live_session(
    signing, db_session, normal_user, state
):
    row = _session(db_session, normal_user, state=state)

    claims = tokens.verify_live_token_for_control(db_session, _expired_token_for(row), "engine-a")

    assert claims.sid == str(row.uuid)


@pytest.mark.parametrize("state", ["ended", "abandoned", "recovered"])
def test_control_refuses_a_session_that_is_over(signing, db_session, normal_user, state):
    row = _session(db_session, normal_user, state=state)

    with pytest.raises(LiveTokenError):
        tokens.verify_live_token_for_control(db_session, _expired_token_for(row), "engine-a")


def test_control_refuses_another_engine(signing, db_session, normal_user):
    row = _session(db_session, normal_user, state="open")

    with pytest.raises(LiveTokenError):
        tokens.verify_live_token_for_control(db_session, _expired_token_for(row), "engine-b")


def test_control_refuses_a_token_for_a_session_that_does_not_exist(signing, db_session):
    token = tokens.mint_live_token(_claims())

    with pytest.raises(LiveTokenError):
        tokens.verify_live_token_for_control(db_session, token, "engine-a")
