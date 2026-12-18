"""The body of a user-create request, with the password policy applied.

``app.schemas.user.UserCreateBase`` holds the fields and the auth_type rules. The
policy check sits here, in the auth layer that owns the policy, so ``app.schemas``
imports nothing from ``app.auth`` (the layers contract in ``backend/pyproject.toml``).
It still runs while the body is parsed, so a weak password is pydantic's model-level
``value_error`` and the route answers 422 with the same body as before the move
(``tests/api/test_auth_endpoints.py::TestWeakPasswordBody``).
"""

from __future__ import annotations

from pydantic import model_validator

from app.auth.password_policy import validate_password
from app.core.auth_types import AUTH_TYPE_LOCAL
from app.schemas.user import UserCreateBase


class UserCreate(UserCreateBase):
    """Schema for creating a new user with password policy validation.

    Password validation is performed against the configured password policy
    when PASSWORD_POLICY_ENABLED is true. The policy enforces:
    - Minimum length (default: 12 characters)
    - Character complexity (uppercase, lowercase, digits, special chars)
    - No user information in password (email username, name parts)

    ``auth_type`` is settable so an admin can pre-provision an LDAP/OIDC/PKI
    account that the external provider matches at first login. Without it every
    admin-created account was ``local`` — and therefore unable to log in at all
    on a deployment that had turned local passwords off.

    ``password`` is required only for ``auth_type == "local"``. An external
    account must NOT carry a local password (``app/auth/utils.py:
    local_password_allowed``), so demanding one would mean storing a credential
    that is, by policy, never accepted.
    """

    @model_validator(mode="after")
    def validate_password_policy(self) -> UserCreate:
        """Check a local account's password against the policy.

        Runs after the base class's auth_type check, which has already refused
        an unknown auth_type, a password on an external account and a local
        account without one.

        Raises:
            ValueError: If the password does not meet policy requirements.
        """
        if (self.auth_type or AUTH_TYPE_LOCAL) != AUTH_TYPE_LOCAL or not self.password:
            return self

        result = validate_password(
            password=self.password,
            email=self.email,
            full_name=self.full_name,
        )
        if not result.is_valid:
            # Combine all errors into a single message
            error_msg = "; ".join(result.errors)
            raise ValueError(f"Password does not meet policy requirements: {error_msg}")

        return self
