"""Wire contract of the instance-wide search synonyms admin API (#1076 SQ-L)."""

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from app.core.constants.search import SEARCH_SYNONYMS_MAX_RULE_CHARS
from app.core.constants.search import SEARCH_SYNONYMS_MAX_RULES
from app.core.constants.search import SEARCH_SYNONYMS_MAX_TERMS_PER_RULE


class SearchSynonymsUpdate(BaseModel):
    """The whole saved state. Bounded here so an oversized body is a 422 before any work."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    rules: list[str] = Field(
        default_factory=list,
        max_length=SEARCH_SYNONYMS_MAX_RULES,
        description="Solr-format rules: 'a, b' (equivalent) or 'a, b => c' (rewrite).",
    )


class SearchSynonymsLimits(BaseModel):
    """The limits on synonym rules."""

    max_rules: int
    max_rule_chars: int
    max_terms_per_rule: int


class SearchSynonymsResponse(BaseModel):
    """The synonym rules with their limits."""

    enabled: bool
    rules: list[str]
    #: False on a managed OpenSearch domain, where the rule file cannot be placed.
    supported: bool
    limits: SearchSynonymsLimits


def current_limits() -> SearchSynonymsLimits:
    """The synonym limits currently in force."""
    return SearchSynonymsLimits(
        max_rules=SEARCH_SYNONYMS_MAX_RULES,
        max_rule_chars=SEARCH_SYNONYMS_MAX_RULE_CHARS,
        max_terms_per_rule=SEARCH_SYNONYMS_MAX_TERMS_PER_RULE,
    )
