"""The live session token: a compact JWS signed with Ed25519 (plan section 3.3).

The browser presents it to the engine, which checks it offline against the public half; Python
checks it again on every ``LiveControl`` call (:func:`verify_live_token_for_control`).

Format (RFC 8037 "EdDSA in JOSE", RFC 8725 "JWT Best Current Practices"): header
``{alg: "EdDSA", kid, typ: "ot-live+jwt"}``. Verifiers accept exactly that ``alg`` and ``typ``
(RFC 8725 sections 3.1 and 3.11), so ``none`` and a symmetric algorithm keyed with the public
bytes are refused. ``kid`` is the first 16 hex characters of the SHA-256 of the public key's
DER ``SubjectPublicKeyInfo``, the name of its file in the engine's ``live-keys`` directory.

``joserfc`` 1.8.0 (the library the rest of the backend uses): ``EdDSA`` is not in its
recommended set, so it must be listed in ``algorithms`` on both encode and decode; and it warns
that ``EdDSA`` is deprecated by RFC 9864 in favour of the fully-specified ``Ed25519``. The plan
fixes ``EdDSA`` because the engine verifies with the ``jsonwebtoken`` crate, which knows no other
name, so the warning is filtered for that one message (below) and nothing else.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

from cryptography.hazmat.primitives import serialization
from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.errors import SecurityWarning
from joserfc.jwk import OKPKey

from app.core.env import env_str
from app.models.live_session import CONTROL_STATES
from app.services.live import session_queries

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

# The only deprecation message of the one algorithm the plan fixes; see the module docstring.
warnings.filterwarnings("ignore", message="EdDSA is deprecated", category=SecurityWarning)

ALGORITHM = "EdDSA"
HEADER_TYP = "ot-live+jwt"
ISSUER = "opentranscribe-api"
AUDIENCE = "ot-engine-live"
#: ``exp - iat`` ceiling in seconds: ``exp`` bounds only the connect.
MAX_LIFETIME_S = 60
KEY_FILE_ENV = "OT_LIVE_TOKEN_KEY_FILE"
KID_HEX_CHARS = 16


class LiveTokenError(Exception):
    """A live token or its key is unusable. The message never carries the token."""


@dataclass(frozen=True)
class LiveTokenClaims:
    """The claims of section 3.3, as typed values."""

    sub: str
    sid: str
    fid: str
    eng: str
    jti: str
    iat: int
    nbf: int
    exp: int
    lang: str
    engs: tuple[str, ...]
    max_s: int
    vp: bool
    idp: str
    txt: str
    fk: str
    org: str | None = None
    #: The deployment's chosen offline Whisper model as the engine names it (``whisper-small``):
    #: live Whisper captions run on it and the streaming model loads only beside it. ``None``
    #: (absent from the token): the engine's own model.
    wm: str | None = None
    #: The chosen Parakeet model when the user's files run on Parakeet (family ``parakeet`` or
    #: ``auto``), as the engine names it; empty for the engine's default Parakeet model. ``None``
    #: (absent): Whisper is the only file model.
    pm: str | None = None

    def to_payload(self) -> dict[str, Any]:
        """The JSON object that is signed (``org``, ``wm``, ``pm`` absent when ``None``)."""
        payload: dict[str, Any] = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": self.sub,
            "sid": self.sid,
            "fid": self.fid,
            "eng": self.eng,
            "jti": self.jti,
            "iat": self.iat,
            "nbf": self.nbf,
            "exp": self.exp,
            "lang": self.lang,
            "engs": list(self.engs),
            "max_s": self.max_s,
            "vp": self.vp,
            "idp": self.idp,
            "txt": self.txt,
            "fk": self.fk,
        }
        if self.org is not None:
            payload["org"] = self.org
        if self.wm is not None:
            payload["wm"] = self.wm
        if self.pm is not None:
            payload["pm"] = self.pm
        return payload

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> LiveTokenClaims:
        """Parse a verified payload.

        Raises:
            LiveTokenError: A claim is missing or has the wrong type.
        """
        try:
            return cls(
                sub=str(payload["sub"]),
                sid=str(payload["sid"]),
                fid=str(payload["fid"]),
                eng=str(payload["eng"]),
                jti=str(payload["jti"]),
                iat=int(payload["iat"]),
                nbf=int(payload["nbf"]),
                exp=int(payload["exp"]),
                lang=str(payload["lang"]),
                engs=tuple(str(e) for e in payload["engs"]),
                max_s=int(payload["max_s"]),
                vp=bool(payload["vp"]),
                idp=str(payload["idp"]),
                txt=str(payload["txt"]),
                fk=str(payload["fk"]),
                org=str(payload["org"]) if payload.get("org") is not None else None,
                wm=str(payload["wm"]) if payload.get("wm") is not None else None,
                pm=str(payload["pm"]) if payload.get("pm") is not None else None,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise LiveTokenError("live token claims are incomplete") from exc


@dataclass(frozen=True)
class LiveSigningKey:
    """The API's Ed25519 key and the ``kid`` the engine finds its public half under."""

    key: OKPKey
    kid: str


def kid_of_public_pem(public_pem: bytes) -> str:
    """The ``kid`` of a public key: first 16 hex of SHA-256 over its DER SubjectPublicKeyInfo."""
    public = serialization.load_pem_public_key(public_pem)
    der = public.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return hashlib.sha256(der).hexdigest()[:KID_HEX_CHARS]


def load_signing_key(path: str) -> LiveSigningKey:
    """Read the private PEM at ``path``.

    Raises:
        LiveTokenError: The file cannot be read or does not hold an Ed25519 private key.
    """
    try:
        with Path(path).open("rb") as handle:
            pem = handle.read()
        private = serialization.load_pem_private_key(pem, password=None)
        public_pem = private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        key = OKPKey.import_key(pem)
        if key.curve_name != "Ed25519" or not key.is_private:
            raise LiveTokenError(f"{KEY_FILE_ENV} is not an Ed25519 private key")
        return LiveSigningKey(key=key, kid=kid_of_public_pem(public_pem))
    except OSError as exc:
        raise LiveTokenError(
            f"{KEY_FILE_ENV}={path} cannot be read ({exc.strerror or type(exc).__name__})"
        ) from None
    except (ValueError, TypeError, JoseError) as exc:
        raise LiveTokenError(f"{KEY_FILE_ENV}={path} is not a usable Ed25519 key") from exc


_cache_lock = threading.Lock()
_cached: tuple[str, LiveSigningKey] | None = None


def signing_key() -> LiveSigningKey:
    """The configured key, read once per path (a failure is not cached).

    Raises:
        LiveTokenError: ``OT_LIVE_TOKEN_KEY_FILE`` is unset or the file is unusable.
    """
    global _cached
    path = env_str(KEY_FILE_ENV).strip()
    if not path:
        raise LiveTokenError(f"{KEY_FILE_ENV} is not set: live sessions are unavailable")
    with _cache_lock:
        if _cached is None or _cached[0] != path:
            _cached = (path, load_signing_key(path))
        return _cached[1]


def mint_live_token(claims: LiveTokenClaims, key: LiveSigningKey | None = None) -> str:
    """Sign ``claims`` as a compact JWS.

    Args:
        claims: The claims; ``exp - iat`` must not exceed :data:`MAX_LIFETIME_S`.
        key: Signing key; the configured one when omitted.

    Raises:
        LiveTokenError: The lifetime is too long or no usable key is configured.
    """
    if claims.exp - claims.iat > MAX_LIFETIME_S or claims.exp <= claims.iat:
        raise LiveTokenError(f"a live token lives at most {MAX_LIFETIME_S} s")
    use = key or signing_key()
    header = {"alg": ALGORITHM, "kid": use.kid, "typ": HEADER_TYP}
    return jwt.encode(
        header, claims.to_payload(), use.key, algorithms=[ALGORITHM], default_type=None
    )


def decode_live_token(token: str, key: LiveSigningKey | None = None) -> LiveTokenClaims:
    """Verify signature, ``alg``, ``typ``, ``kid``, ``iss`` and ``aud``; NOT ``exp`` or ``nbf``.

    Raises:
        LiveTokenError: The token is not a valid live token of this deployment.
    """
    use = key or signing_key()
    try:
        decoded = jwt.decode(token, use.key, algorithms=[ALGORITHM])
        registry = jwt.BaseClaimsRegistry(
            iss={"essential": True, "value": ISSUER},
            aud={"essential": True, "value": AUDIENCE},
        )
        # BaseClaimsRegistry checks only the claims named here: unlike JWTClaimsRegistry it never
        # applies exp/nbf, which bound the connect and are the engine's to enforce.
        registry.validate(decoded.claims)
    except JoseError as exc:
        raise LiveTokenError("live token rejected") from exc
    if decoded.header.get("typ") != HEADER_TYP or decoded.header.get("kid") != use.kid:
        raise LiveTokenError("live token rejected")
    return LiveTokenClaims.from_payload(decoded.claims)


def verify_live_token_for_control(
    db: Session, token: str, engine_id: str, states: tuple[str, ...] = CONTROL_STATES
) -> LiveTokenClaims:
    """What a ``LiveControl`` call must prove (plan section 3.3, "Presenting the token").

    Checks the signature, ``aud`` and ``typ``, that ``sid`` names a session in state ``minted``,
    ``open`` or ``ending``, and that ``eng`` equals ``engine_id``, the engine making the call and
    the one the session's slot was reserved on. It does NOT check ``exp``: the session row, not
    the clock, says whether a session is alive.

    Args:
        db: A session for the one state lookup.
        token: The compact JWS the engine received from the browser.
        engine_id: The caller's engine id.
        states: The session states that count as alive; a call that is idempotent after the
            session ended (``SessionEnded``) adds ``ended``.

    Raises:
        LiveTokenError: Any check failed. Callers answer one status for all of them.
    """
    claims = decode_live_token(token)
    if claims.eng != engine_id:
        raise LiveTokenError("live token rejected")
    row = session_queries.get_session_by_uuid_in_states(db, claims.sid, states)
    if row is None or row.engine_id != engine_id:
        raise LiveTokenError("live token rejected")
    return claims
