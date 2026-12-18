"""Pydantic schemas for ASR provider settings."""

import re
from datetime import datetime
from enum import StrEnum
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel
from pydantic import Field
from pydantic import field_validator
from pydantic import model_validator

from app.schemas.pipeline import ASRSwitchResult


class ASRProvider(StrEnum):
    """The ASR providers a configuration can name."""

    LOCAL = "local"
    DEEPGRAM = "deepgram"
    ASSEMBLYAI = "assemblyai"
    OPENAI = "openai"
    GOOGLE = "google"
    AZURE = "azure"
    AWS = "aws"
    SPEECHMATICS = "speechmatics"
    GLADIA = "gladia"
    OPENAI_COMPATIBLE = "openai_compatible"
    PYANNOTE = "pyannote"


# Maximum length for an API key. Cloud provider keys are typically < 256 characters;
# a generous cap of 8192 bytes blocks resource-exhaustion attacks.
MAX_API_KEY_LEN = 8192

# Azure and AWS regions are curated allowlists — unknown values are rejected.
VALID_AZURE_REGIONS = frozenset(
    {
        "westus",
        "westus2",
        "eastus",
        "eastus2",
        "centralus",
        "northcentralus",
        "southcentralus",
        "westeurope",
        "northeurope",
        "uksouth",
        "ukwest",
        "francecentral",
        "germanywestcentral",
        "switzerlandnorth",
        "australiaeast",
        "australiasoutheast",
        "southeastasia",
        "eastasia",
        "japaneast",
        "japanwest",
        "koreacentral",
        "koreasouth",
        "canadacentral",
        "canadaeast",
        "brazilsouth",
        "southafricanorth",
        "uaenorth",
    }
)
VALID_AWS_REGIONS = frozenset(
    {
        "us-east-1",
        "us-east-2",
        "us-west-1",
        "us-west-2",
        "ca-central-1",
        "ca-west-1",
        "eu-west-1",
        "eu-west-2",
        "eu-west-3",
        "eu-central-1",
        "eu-north-1",
        "eu-south-1",
        "ap-southeast-1",
        "ap-southeast-2",
        "ap-southeast-3",
        "ap-northeast-1",
        "ap-northeast-2",
        "ap-northeast-3",
        "ap-south-1",
        "ap-east-1",
        "sa-east-1",
        "me-south-1",
        "af-south-1",
    }
)


def _validate_base_url_value(base_url: str | None) -> str | None:
    """Validate that base_url uses http/https scheme (SSRF protection)."""
    if not base_url:
        return base_url
    stripped = base_url.strip()
    if not re.match(r"^https?://", stripped, re.IGNORECASE):
        raise ValueError("base_url must begin with http:// or https://")
    return stripped


def _require_base_url_for_provider(provider: str | None, base_url: str | None) -> None:
    """``openai_compatible`` has no vendor default: a base URL (without credentials) is required."""
    if provider != "openai_compatible":
        return
    if not base_url or not base_url.strip():
        raise ValueError("base_url is required for the openai_compatible provider")
    parts = urlsplit(base_url.strip())
    if not parts.hostname:
        raise ValueError("base_url must include a host")
    if parts.username or parts.password:
        raise ValueError("base_url must not contain credentials; use the API key field")


def _validate_api_key_length_value(api_key: str | None) -> str | None:
    """Validate that API key does not exceed the safe maximum length."""
    if api_key and len(api_key) > MAX_API_KEY_LEN:
        raise ValueError(f"api_key must not exceed {MAX_API_KEY_LEN} characters")
    return api_key


def _validate_region_for_provider(provider: str | None, region: str | None) -> None:
    """Validate that region is on the allowlist for providers that require one."""
    if not region:
        return
    if provider == "azure" and region not in VALID_AZURE_REGIONS:
        raise ValueError(f"Unknown Azure region '{region}'")
    if provider == "aws" and region not in VALID_AWS_REGIONS:
        raise ValueError(f"Unknown AWS region '{region}'")


TimestampGranularity = Literal["word", "segment", "none"]


class ASRModelCapabilities(BaseModel):
    """What the active transcription model can do (``/asr-settings/status``).

    Model-level values win over provider-level ones (``ASRProviderFactory.get_model_
    capabilities``): OpenAI as a provider returns no speakers, its ``-diarize`` model does.
    """

    provider: str
    model_id: str
    supports_translation: bool
    language_support: str
    languages: int | None = None
    supports_diarization: bool
    timestamp_granularity: TimestampGranularity


class ASRModelInfo(BaseModel):
    """One model a provider offers."""

    id: str
    display_name: str
    description: str
    price_per_min_batch: float | None = None
    price_per_min_stream: float | None = None
    languages: int | None = None
    is_default: bool = False
    is_medical: bool = False
    supports_diarization: bool = False
    supports_vocabulary: bool = False
    supports_translation: bool = False
    supports_confidence: bool = False
    max_file_size_mb: int | None = None
    # Present only where the model differs from its provider entry.
    timestamp_granularity: TimestampGranularity | None = None
    # Local models only: whether the engine serves the model now (the pickers read this).
    downloaded: bool | None = None
    # Local models only: what the catalog says about the weights, the licence and the fit.
    family: str | None = None
    approx_bytes: int | None = None
    vram_hint_gb: float | None = None
    language_support: str | None = None
    language_count: int | None = None
    timestamp_grid_ms: int | None = None
    commercial_use: bool | None = None
    licence_id: str | None = None
    licence_url: str | None = None
    recommended_for: list[str] | None = None


class ASRProviderInfo(BaseModel):
    """One ASR provider with the capabilities and requirements the client needs."""

    id: str
    display_name: str
    requires_api_key: bool
    requires_access_key_id: bool = False  # AWS-only: needs an Access Key ID + Secret
    requires_region: bool = False
    supports_custom_url: bool = False
    supports_diarization: bool
    timestamp_granularity: TimestampGranularity
    supports_vocabulary: bool
    supports_translation: bool
    description: str = ""
    status: str = "experimental"  # "tested", "experimental", or "coming_soon"
    status_note: str = ""  # Shown as warning when experimental
    diarization_quality: str = ""  # Quality note about built-in diarization
    # An admin's view only: whether plain users may use this provider.
    allowed_for_users: bool | None = None
    models: list[ASRModelInfo]


class ASRProviderCatalog(BaseModel):
    """The catalogue of ASR providers."""

    providers: list[ASRProviderInfo]


class UserASRSettingsBase(BaseModel):
    """The fields shared by every user ASR configuration."""

    name: str
    provider: ASRProvider
    model_name: str
    base_url: str | None = None
    region: str | None = None
    access_key_id: str | None = None  # AWS access key ID (an identifier, not a secret)
    is_active: bool = True
    is_shared: bool = False

    @field_validator("access_key_id")
    @classmethod
    def validate_access_key_id(cls, v: str | None) -> str | None:
        """Reject an access key id longer than 200 characters."""
        if v and len(v.strip()) > 200:
            raise ValueError("access_key_id must not exceed 200 characters")
        return v.strip() if v else v

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        """Strip the name and reject an empty one."""
        v = v.strip()
        if not v:
            raise ValueError("Name cannot be empty")
        if len(v) > 100:
            raise ValueError("Name must be 100 characters or less")
        return v

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, v: str | None) -> str | None:
        """Validate the provider base URL."""
        return _validate_base_url_value(v)


class UserASRSettingsCreate(UserASRSettingsBase):
    """The request body that creates a user ASR configuration."""

    api_key: str | None = None

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, v: str | None) -> str | None:
        """Reject an API key outside the allowed length."""
        return _validate_api_key_length_value(v)

    @model_validator(mode="after")
    def validate_region_for_provider(self) -> "UserASRSettingsCreate":
        """Reject a region the provider does not offer."""
        _validate_region_for_provider(self.provider.value, self.region)
        _require_base_url_for_provider(self.provider.value, self.base_url)
        return self


class UserASRSettingsUpdate(BaseModel):
    """The request body that changes a user ASR configuration; ``None`` fields stay unchanged."""

    name: str | None = None
    provider: ASRProvider | None = None
    model_name: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    region: str | None = None
    access_key_id: str | None = None
    is_active: bool | None = None
    is_shared: bool | None = None

    @field_validator("name", "provider", "model_name", "is_active", "is_shared", mode="before")
    @classmethod
    def reject_explicit_null(cls, v: object) -> object:
        """Omit these to leave them alone; their columns are NOT NULL, so null has no meaning."""
        if v is None:
            raise ValueError("may be omitted but not null")
        return v

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, v: str | None) -> str | None:
        """Reject an API key outside the allowed length."""
        return _validate_api_key_length_value(v)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, v: str | None) -> str | None:
        """Validate the provider base URL."""
        return _validate_base_url_value(v)


class UserASRSettingsResponse(UserASRSettingsBase):
    """A user ASR configuration as returned to the client, without its secrets."""

    uuid: UUID
    has_api_key: bool
    has_access_key_id: bool = False
    last_tested: datetime | None = None
    test_status: str | None = None
    test_message: str | None = None
    is_shared: bool = False
    shared_at: datetime | None = None
    owner_name: str | None = None
    owner_role: str | None = None
    is_own: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class ASRSettingsList(BaseModel):
    """The user's ASR configurations."""

    configs: list[UserASRSettingsResponse]
    shared_configs: list[UserASRSettingsResponse] = []
    active_config_uuid: UUID | None = None


class ASRConnectionTestRequest(BaseModel):
    """The request body that tests an ASR connection."""

    provider: ASRProvider
    api_key: str | None = None
    access_key_id: str | None = None  # AWS access key ID (Secret arrives via api_key)
    base_url: str | None = None
    region: str | None = None
    model_name: str | None = None

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, v: str | None) -> str | None:
        """Reject an API key outside the allowed length."""
        return _validate_api_key_length_value(v)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, v: str | None) -> str | None:
        """Validate the provider base URL."""
        return _validate_base_url_value(v)

    @model_validator(mode="after")
    def validate_region_for_provider(self) -> "ASRConnectionTestRequest":
        """Reject a region the provider does not offer."""
        _validate_region_for_provider(self.provider.value, self.region)
        _require_base_url_for_provider(self.provider.value, self.base_url)
        return self


class SetActiveASRConfigRequest(BaseModel):
    """The request body that makes one ASR configuration the active one."""

    # Both fields are optional so callers can send either name.
    # At least one must be provided; endpoint validation enforces this.
    config_uuid: UUID | None = None  # canonical field name
    uuid: UUID | None = None  # spec-compatibility alias

    def resolved_uuid(self) -> UUID | None:
        """Return whichever of config_uuid / uuid was provided, preferring config_uuid."""
        return self.config_uuid or self.uuid


class ASRStatusResponse(BaseModel):
    """Whether the user has ASR settings and which one is active."""

    has_settings: bool
    active_config: UserASRSettingsResponse | None = None
    using_local_default: bool
    deployment_mode: str
    asr_configured: bool
    # Convenience fields so callers don't have to unpack active_config
    active_provider: str | None = None
    active_model: str | None = None
    active_config_uuid: UUID | None = None
    is_cloud_provider: bool = False
    engine_backend_active: bool = Field(
        False,
        description="Whether the engine backend serves local transcription, so any downloaded "
        "catalog model can be chosen per file.",
    )
    active_model_capabilities: ASRModelCapabilities | None = None


class ASRConfigDeleted(ASRSwitchResult):
    """Result of deleting one or all ASR configurations: the switch shape plus the reset.

    ``config_uuid`` is the config active afterwards (``null``: none) and ``pipeline_issues``
    the caller's pipeline after the delete, as for ``set-active`` (#1236).
    """

    deleted: bool = True
    diarizer_source_reverted: bool = Field(
        False,
        description=(
            "The caller's speaker detection was set to a deleted configuration "
            "(source asr_config) and has been reset to the default (#1226)."
        ),
    )
