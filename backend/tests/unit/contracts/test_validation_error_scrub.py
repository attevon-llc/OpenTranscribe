"""A 422 never echoes a password, token or secret back (``app/api/validation_errors.py``).

FastAPI's default validation body carries each error's ``input``. For a field-level error that
is the field's value (a too-short password); for a model-level error it is the whole request
body. Both shapes must lose ``input`` when a secret is involved, and only then.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.api.validation_errors import scrub_errors

SECRET = "hunter2-not-a-real-secret"

SECRET_FIELDS = [
    "password",
    "current_password",
    "new_password",
    "access_token",
    "refresh_token",
    "mfa_token",
    "token",
    "secret",
    "smtp_password",
    "ldap_bind_password",
    "smb_password",
    "exchange_password",
    "s3_secret_key",
    "oidc_client_secret",
    "m365_client_secret",
    "proxy_shared_secret",
]


@pytest.mark.parametrize("field", SECRET_FIELDS)
def test_a_field_level_error_on_a_secret_drops_its_input(field):
    errors = [{"type": "string_too_short", "loc": ("body", field), "msg": "short", "input": SECRET}]

    scrubbed = scrub_errors(errors)

    assert "input" not in scrubbed[0]
    assert SECRET not in repr(scrubbed)
    assert scrubbed[0]["loc"] == ("body", field)


@pytest.mark.parametrize("field", SECRET_FIELDS)
def test_a_model_level_error_whose_body_holds_a_secret_drops_its_input(field):
    body = {"email": "a@example.com", field: SECRET}
    errors = [{"type": "value_error", "loc": ("body",), "msg": "bad", "input": body}]

    assert SECRET not in repr(scrub_errors(errors))


def test_an_error_with_no_secret_keeps_its_input():
    """The control: scrubbing everything would also pass the cases above."""
    errors: list[dict[str, Any]] = [
        {"type": "string_too_short", "loc": ("body", "full_name"), "msg": "s", "input": "Al"},
        {"type": "value_error", "loc": ("body",), "msg": "b", "input": {"email": "a@b.c"}},
    ]

    assert scrub_errors(errors) == errors
