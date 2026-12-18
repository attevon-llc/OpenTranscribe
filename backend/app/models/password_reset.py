"""Password reset token model for self-service password recovery."""

from app.db.base import Base
from app.models.column_mixins import IntIdMixin
from app.models.column_mixins import SingleUseTokenMixin
from app.models.column_mixins import UserOwnedMixin


class PasswordResetToken(IntIdMixin, UserOwnedMixin, SingleUseTokenMixin, Base):
    """Stores hashed password reset tokens with expiration and one-time use."""

    __tablename__ = "password_reset_token"
