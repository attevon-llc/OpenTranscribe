"""Wire schemas of the logout, MFA-disable and OIDC-login responses."""

from pydantic import BaseModel
from pydantic import Field


class MessageResponse(BaseModel):
    """A one-line human-readable outcome."""

    message: str


class LogoutAllResponse(MessageResponse):
    """``POST /auth/logout/all``: how many refresh tokens the call revoked."""

    sessions_revoked: int = Field(ge=0)


class OIDCAuthorizationUrl(BaseModel):
    """``GET /auth/oidc/login``: where the browser is sent to sign in at the identity provider."""

    authorization_url: str
