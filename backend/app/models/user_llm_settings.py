"""
SQLAlchemy models for user LLM provider settings
"""

import uuid as uuid_pkg
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import UniqueConstraint
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.core.enums import LLMErrorCode
from app.core.llm_providers import uses_aws_credentials
from app.db.base import Base
from app.utils.uuid7 import uuid7

if TYPE_CHECKING:
    from app.models.user import User

#: v491 holds a frozen copy in its CHECK; a test compares the two.
ERROR_CODES: tuple[str, ...] = tuple(c.value for c in LLMErrorCode)


class UserLLMSettings(Base):
    """
    Model for storing user-specific LLM provider configurations

    Each user can have multiple LLM provider configurations. The active configuration
    is tracked via the UserSetting table with key 'active_llm_config_id'.
    API keys are stored encrypted for security.
    """

    __tablename__ = "user_llm_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7, index=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(
        String(100), nullable=False
    )  # User-friendly name for the configuration

    # Provider configuration
    provider: Mapped[str] = mapped_column(
        String(50), nullable=False, index=True
    )  # openai, vllm, ollama, claude, custom
    model_name: Mapped[str] = mapped_column(String(100), nullable=False)
    api_key: Mapped[str | None] = mapped_column(Text, nullable=True)  # Encrypted API key
    base_url: Mapped[str | None] = mapped_column(String(500), nullable=True)  # Custom endpoint URL

    # Optional settings
    max_tokens: Mapped[int] = mapped_column(
        Integer, default=8192, nullable=False
    )  # Model's context window in tokens (user-configured)
    temperature: Mapped[str] = mapped_column(
        String(10), default="0.3", nullable=False
    )  # Store as string to avoid float precision issues

    # Status tracking
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    #: v495. A disabled connection is never resolved for a task or as the default, and cannot be
    #: made the default; ``is_active`` (the exclusive "default" mirror) is a different thing.
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )
    last_tested: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    test_status: Mapped[str | None] = mapped_column(
        String(20), nullable=True
    )  # success, failed, pending
    test_message: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )  # Error message or success details

    # Runtime health (v491), written from real traffic by
    # ``services/llm_connection_health.record_outcome``. ``last_error_code`` is one of
    # ``ERROR_CODES``, never provider text (which can echo the prompt).
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)

    #: Non-secret provider settings (v491; Vertex: ``project_id``, ``region``, plan section
    #: 5.2). The allowed keys and their patterns are the provider's ``ProviderSpec.options``;
    #: NULL = none (``none_as_null``: Python ``None`` is SQL NULL, never JSON ``null``, which
    #: the v491 CHECK refuses). Secrets never go here; they stay in the encrypted ``api_key`` column.
    provider_options: Mapped[dict[str, str] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )

    # Sharing
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    shared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Timestamps
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="llm_settings")

    # Table constraints
    __table_args__ = (
        # Ensure unique configuration names per user
        UniqueConstraint("user_id", "name", name="_user_llm_config_name_unique"),
        Index("ix_user_llm_settings_user_provider", "user_id", "provider"),
        CheckConstraint(
            "last_error_code IS NULL OR last_error_code IN ("
            + ", ".join(f"'{c}'" for c in ERROR_CODES)
            + ")",
            name="ck_user_llm_settings_last_error_code",
        ),
        CheckConstraint(
            "provider_options IS NULL OR jsonb_typeof(provider_options) = 'object'",
            name="ck_user_llm_settings_provider_options",
        ),
    )

    @property
    def has_api_key(self) -> bool:
        """Indicates whether an API key is stored (computed property for schema compatibility).

        A Bedrock row keeps its region and AWS credentials in the same column, but they are
        not an API key: ``has_aws_credentials`` reports those.
        """
        return bool(self.api_key) and not uses_aws_credentials(self.provider)

    @property
    def aws_region(self) -> str | None:
        """Bedrock only: the region stored in the encrypted blob (not a secret)."""
        return self._bedrock_public()[0]

    @property
    def has_aws_credentials(self) -> bool:
        """Bedrock only: whether the row stores its own AWS key pair. Never the key itself."""
        return self._bedrock_public()[1]

    def _bedrock_public(self) -> tuple[str | None, bool]:
        if not uses_aws_credentials(self.provider) or not self.api_key:
            return None, False
        # Lazy: the blob format lives with the Bedrock service, and this keeps the models
        # package free of an import-time dependency on it.
        from app.services.llm.bedrock_settings import public_view

        return public_view(str(self.api_key))

    def __repr__(self) -> str:
        return f"<UserLLMSettings(user_id={self.user_id}, name={self.name}, provider={self.provider}, model={self.model_name})>"
