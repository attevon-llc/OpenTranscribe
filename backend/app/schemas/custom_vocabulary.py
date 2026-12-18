"""Pydantic schemas for custom vocabulary management."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel
from pydantic import field_validator

from app.models.custom_vocabulary import SUPPORTED_DOMAINS

# Hard limits; the database column sizes match them.
MAX_TERM_LEN = 200
MAX_CATEGORY_LEN = 100


def _clean_term(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("Term cannot be empty")
    if len(value) > MAX_TERM_LEN:
        raise ValueError(f"Term must be {MAX_TERM_LEN} characters or less")
    return value


def _check_domain(value: str) -> str:
    if value not in SUPPORTED_DOMAINS:
        raise ValueError(f"Domain must be one of: {', '.join(SUPPORTED_DOMAINS)}")
    return value


def _check_category(value: str | None) -> str | None:
    if value is not None and len(value) > MAX_CATEGORY_LEN:
        raise ValueError(f"Category must be {MAX_CATEGORY_LEN} characters or less")
    return value


class CustomVocabularyBase(BaseModel):
    """The fields every vocabulary body shares; ``is_active`` is parsed as a boolean."""

    term: str
    domain: str = "general"
    category: str | None = None
    is_active: bool = True

    @field_validator("term")
    @classmethod
    def validate_term(cls, v: str) -> str:
        """Strip the term and bound its length."""
        return _clean_term(v)

    @field_validator("domain")
    @classmethod
    def validate_domain(cls, v: str) -> str:
        """Accept only a supported domain."""
        return _check_domain(v)

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: str | None) -> str | None:
        """Bound the category length."""
        return _check_category(v)


class CustomVocabularyCreate(CustomVocabularyBase):
    """Body of the create route and of each bulk-import item."""


class CustomVocabularyUpdate(BaseModel):
    """A partial update: a field that is absent is left alone, and only ``category`` may be null."""

    term: str | None = None
    domain: str | None = None
    category: str | None = None
    is_active: bool | None = None

    @field_validator("term", "domain", "is_active", mode="before")
    @classmethod
    def reject_null(cls, v: Any) -> Any:
        """Refuse an explicit null: an absent field is how a caller leaves it alone."""
        if v is None:
            raise ValueError("must not be null")
        return v

    @field_validator("term")
    @classmethod
    def validate_term(cls, v: str) -> str:
        """Strip the term and bound its length."""
        return _clean_term(v)

    @field_validator("domain")
    @classmethod
    def validate_domain(cls, v: str) -> str:
        """Accept only a supported domain."""
        return _check_domain(v)

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: str | None) -> str | None:
        """Bound the category length."""
        return _check_category(v)


class CustomVocabularyResponse(BaseModel):
    """A term as the API returns it (no input validators: stored rows are not re-judged)."""

    id: int
    user_id: int | None = None
    term: str
    domain: str
    category: str | None = None
    is_active: bool
    is_system: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}


class CustomVocabularyList(BaseModel):
    """The caller's own terms and the shared ones visible in the active tenant."""

    terms: list[CustomVocabularyResponse]
    system_terms: list[CustomVocabularyResponse]
    total: int
    total_system: int


class CustomVocabularyBulkImport(BaseModel):
    """A bulk-import request.

    ``terms`` stays untyped on purpose: the route validates each item on its own and reports the
    bad ones in ``errors``, so one bad item must not refuse the whole request with a 422.
    """

    terms: Any = []


class CustomVocabularyBulkResult(BaseModel):
    """What a bulk import did."""

    created: int
    skipped: int
    errors: list[str]
    message: str
