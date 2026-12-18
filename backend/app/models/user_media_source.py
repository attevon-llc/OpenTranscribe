"""SQLAlchemy model for user media source settings."""

from typing import TYPE_CHECKING

from sqlalchemy import Boolean
from sqlalchemy import Index
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import UniqueConstraint
from sqlalchemy import text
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


class UserMediaSource(
    IntIdMixin, UuidMixin, UserOwnedMixin, SharingMixin, ServerTimestampsMixin, Base
):
    """User-specific media source configuration for authenticated downloads."""

    __tablename__ = "user_media_source"

    hostname: Mapped[str] = mapped_column(String(255), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(50), nullable=False, default="mediacms")
    username: Mapped[str | None] = mapped_column(Text, nullable=True)
    password: Mapped[str | None] = mapped_column(Text, nullable=True)  # AES-256-GCM encrypted
    verify_ssl: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    user: Mapped["User"] = relationship("User", back_populates="media_sources")

    __table_args__ = (
        UniqueConstraint("user_id", "hostname", name="_user_media_source_host_unique"),
        Index(
            "ix_user_media_source_shared",
            "is_shared",
            postgresql_where=text("is_shared = TRUE"),
        ),
    )

    @property
    def has_credentials(self) -> bool:
        """Whether both a username and a password are stored."""
        return bool(self.username and self.password)

    def __repr__(self) -> str:
        """Render the source without its credentials, for logs."""
        return (
            f"<UserMediaSource(user_id={self.user_id}, hostname={self.hostname!r}, "
            f"provider={self.provider_type})>"
        )
