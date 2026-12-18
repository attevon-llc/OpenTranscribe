"""SQLAlchemy model for user ASR provider settings."""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean
from sqlalchemy import DateTime
from sqlalchemy import Index
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.models.column_mixins import IntIdMixin
from app.models.column_mixins import ServerTimestampsMixin
from app.models.column_mixins import SharingMixin
from app.models.column_mixins import UserOwnedMixin
from app.models.column_mixins import UuidMixin

if TYPE_CHECKING:
    from app.models.user import User


class UserASRSettings(
    IntIdMixin, UuidMixin, UserOwnedMixin, SharingMixin, ServerTimestampsMixin, Base
):
    """User-specific ASR provider configuration. Mirrors UserLLMSettings pattern."""

    __tablename__ = "user_asr_settings"

    name: Mapped[str] = mapped_column(String(100), nullable=False)

    provider: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    model_name: Mapped[str] = mapped_column(String(100), nullable=False)
    api_key: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )  # AES-256-GCM encrypted (AWS: the secret access key)
    access_key_id: Mapped[str | None] = mapped_column(
        String(200), nullable=True
    )  # AES-256-GCM encrypted (AWS access key ID)
    base_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    region: Mapped[str | None] = mapped_column(String(50), nullable=True)  # For Azure / AWS

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_tested: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    test_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    test_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    user: Mapped["User"] = relationship("User", back_populates="asr_settings")

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="_user_asr_config_name_unique"),
        Index("ix_user_asr_settings_user_prov", "user_id", "provider"),
    )

    @property
    def has_api_key(self) -> bool:
        """Whether an API key is stored."""
        return bool(self.api_key)

    def __repr__(self) -> str:
        """Render the settings without the API key, for logs."""
        return f"<UserASRSettings(user_id={self.user_id}, name={self.name!r}, provider={self.provider})>"
