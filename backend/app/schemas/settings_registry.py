"""Wire shapes of the settings registry routes (``/admin/settings/registry``).

Each item tells an admin page where a moved setting's value comes from (``source``: the
database, ``.env`` or the coded default) so the page can say "set in .env" beside the field.
A secret's value never leaves the server: ``value`` is ``null`` and ``is_set`` says whether one
is configured.
"""

from __future__ import annotations

from typing import Annotated
from typing import Literal

from pydantic import BaseModel
from pydantic import Field

SettingValue = bool | int | float | str | None


class RegistrySetting(BaseModel):
    """One registry setting and the source of its effective value."""

    env_name: str = Field(description="The environment variable a deployment may set")
    store: Literal["auth_config", "system_settings", "auth_mail", "none"]
    key: str | None = Field(description="The stored key, or null when nothing stores it")
    page: str = Field(description="The admin page slug that shows it")
    area: str = Field(description="The page's top-level area")
    editable: bool = Field(description="An admin can store a value for it")
    sensitive: bool = Field(description="A secret: only is_set is reported")
    source: Literal["database", "env", "default"]
    value: SettingValue = Field(description="The effective value; null for a secret")
    is_set: bool = Field(description="The effective value is not empty")


class RegistrySettingsResponse(BaseModel):
    """Every registry setting, in registry order (a fixed list of under 200 items)."""

    items: list[RegistrySetting]


class RegistrySettingUpdate(BaseModel):
    """An admin's value for a ``system_settings`` registry setting."""

    value: bool | int | float | Annotated[str, Field(max_length=4000)] = Field(
        description="Checked against the setting's type"
    )
