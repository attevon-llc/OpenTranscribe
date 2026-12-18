"""Verify a JWT on the WebSocket and SAML paths, auditing the FIPS legacy fallback.

It lived in ``app.core.security`` and imported ``app.auth.audit`` inside the function, a
``core -> auth`` edge the layers contract had to ignore. The accept list and the
signing algorithm stay in ``core.security`` (``accepted_algorithms``,
``signing_algorithm``), the one owner of that question for every verifier.
"""

from __future__ import annotations

import contextlib
from typing import Any

from joserfc import jwt
from joserfc.errors import JoseError
from joserfc.jwk import OctKey
from joserfc.jws import extract_compact
from joserfc.jwt import JWTClaimsRegistry

from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.auth_types import TOKEN_TYPE_ACCESS
from app.core.config import settings
from app.core.exceptions import AuthenticationError
from app.core.security import accepted_algorithms
from app.core.security import signing_algorithm


def verify_token(token: str, expected_type: str | None = TOKEN_TYPE_ACCESS) -> dict[str, Any]:
    """Verify a JWT token and return its payload.

    Args:
        token: The encoded JWT.
        expected_type: Required value of the ``type`` claim. Defaults to
            ``access`` so a caller must opt out deliberately; pass ``None`` only
            when the token's purpose is checked elsewhere. This is what stops an
            MFA half-token or a refresh token from being replayed as an access
            token — both are signed with the same key and, in non-FIPS mode, an
            algorithm this function accepts.

    The accepted algorithms come from :func:`accepted_algorithms` — the one owner of
    that question, shared with both request-path verifiers in
    ``api/endpoints/auth/dependencies.py`` and with
    ``auth/token_service.verify_token_with_fallback``. This function is the
    WebSocket and SAML verifier; when it kept its own list, a FIPS-strict deployment
    refused every WebSocket handshake while HTTP kept working.

    When a token uses the legacy algorithm but FIPS 140-3 mode is active, the
    fallback is audited for compliance tracking — that record is how an operator
    knows the migration window can be closed.
    """
    # Check token header algorithm for audit logging
    token_algorithm = None
    with contextlib.suppress(JoseError):  # unparseable header is handled by decode below
        token_algorithm = extract_compact(token.encode()).headers().get("alg")

    is_fips_140_3 = settings.fips_140_3_active
    token_purpose = expected_type or TOKEN_TYPE_ACCESS
    current_algorithm = signing_algorithm(token_purpose)

    try:
        key = OctKey.import_key(settings.JWT_SECRET_KEY)
        token_obj = jwt.decode(token, key, algorithms=accepted_algorithms(token_purpose))
        # joserfc verifies the signature/algorithm only — exp is not checked
        # automatically (unlike python-jose), so it's validated explicitly here.
        JWTClaimsRegistry(exp={"essential": True}).validate(token_obj.claims)
        payload: dict[str, Any] = token_obj.claims

        if expected_type is not None and payload.get("type") != expected_type:
            raise AuthenticationError(
                "Invalid authentication credentials",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Audit the dual-accept fallback in FIPS 140-3 mode: a token signed with
        # something OTHER than what this deployment currently signs with is the only
        # thing keeping the migration window open, so it is the thing worth counting.
        #
        # This used to compare against the literal "HS256". On a FIPS deployment left
        # at the default JWT_ALGORITHM=HS256 that names the CURRENT algorithm, so it
        # fired on every single verification — an audit stream that says "legacy
        # fallback" about every request tells an operator nothing about when the
        # window can close, which is the one question it exists to answer.
        if is_fips_140_3 and token_algorithm and token_algorithm != current_algorithm:
            audit_logger.log(
                event_type=AuditEventType.AUTH_TOKEN_VERIFY,
                outcome=AuditOutcome.SUCCESS,
                details={
                    "warning": "legacy_algorithm_fallback",
                    "used_algorithm": token_algorithm,
                    "required_algorithm": current_algorithm,
                },
            )

        return payload
    except JoseError as e:
        raise AuthenticationError(
            "Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        ) from e
