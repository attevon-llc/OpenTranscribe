"""Every engine setting the API stores has a description to store beside it."""

from __future__ import annotations

from app.api.endpoints.engine_roles.engine_settings import _DESCRIPTIONS
from app.api.endpoints.engine_roles.engine_settings import _ENV_DEFAULTS
from app.api.endpoints.engine_roles.engine_settings import _KEYS


def test_every_setting_has_a_description_and_a_default() -> None:
    """``update`` writes ``_DESCRIPTIONS[field]`` with the value, so a setting without one
    would fail on first write rather than at import."""
    assert set(_DESCRIPTIONS) == set(_KEYS) == set(_ENV_DEFAULTS)
