"""Wire shape of the login form a protected-media provider offers the upload dialog."""

from pydantic import BaseModel
from pydantic import Field


class AuthField(BaseModel):
    """One input of a provider's login form."""

    name: str = Field(description="Request field the value is sent in")
    label: str = Field(description="Text shown beside the input")
    type: str = Field(description="HTML input type, such as text or password")


class ProtectedMediaAuthConfig(BaseModel):
    """A provider's login form. It never carries a credential."""

    hosts: list[str] = Field(description="Configured hosts the form applies to")
    hosts_with_stored_credentials: list[str] = Field(
        description="Hosts for which the caller already has a stored login"
    )
    auth_type: str = Field(description="Kind of login the provider expects")
    fields: list[AuthField] = Field(description="Inputs to render, in order")
