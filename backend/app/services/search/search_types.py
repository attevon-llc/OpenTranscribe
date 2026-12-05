"""The result shapes a transcript search returns (file hits, their occurrences, the page)."""

from dataclasses import dataclass
from dataclasses import field
from typing import Any


class SearchCountUnavailableError(RuntimeError):
    """``count_matches`` could not produce a trustworthy count.

    Reporting a failed count as ``0`` is a content oracle (issue #817): a caller polling the
    count while searching for a term would learn whether it exists somewhere they cannot see,
    since "0 matches" and "the search itself failed" would be indistinguishable. Callers answer
    503 (the find bar) or ``null`` (the source pills) instead.
    """


@dataclass
class SearchOccurrence:
    """A single matching snippet within a file."""

    snippet: str
    speaker: str
    start_time: float
    end_time: float
    chunk_index: int
    score: float
    match_type: str = "content"  # "content", "title", or "speaker"
    speaker_highlighted: str = ""  # Speaker name with <mark> tags if matched
    has_keyword_match: bool = True  # False for semantic-only hits (no highlights)
    highlight_type: str = "keyword"  # "keyword" or "semantic"
    chunk_id: str = ""  # index document id; internal, lets the page highlight pass find the chunk


@dataclass
class SearchHit:
    """A file-level search result with multiple occurrences."""

    file_uuid: str
    file_id: int
    title: str
    speakers: list[str]
    tags: list[str]
    upload_time: str
    language: str
    content_type: str = ""
    relevance_score: float = 0.0
    occurrences: list[SearchOccurrence] = field(default_factory=list)
    total_occurrences: int = 0
    title_highlighted: str = ""  # Title with <mark> tags if matched
    keyword_occurrences: int = 0  # Count of hits with actual keyword highlights
    semantic_only: bool = False  # True if no keyword matches, only semantic
    semantic_confidence: str = ""  # "", "high", or "low" for semantic-only hits
    match_sources: list[str] = field(
        default_factory=list
    )  # e.g. ["content", "title", "speaker", "semantic"]
    relevance_percent: int = 0  # 0-100 relevance confidence for display
    duration: float = 0.0  # Duration in seconds
    file_size: int = 0  # File size in bytes
    semantic_occurrences: int = 0  # Count of semantic-only occurrences
    has_both_match_types: bool = False  # True if file has both keyword AND semantic matches


@dataclass
class SearchResponse:
    """Complete search response."""

    query: str
    results: list[SearchHit]
    total_results: int
    total_files: int
    page: int
    page_size: int
    total_pages: int
    search_time_ms: float
    filters_applied: dict[str, Any] = field(default_factory=dict)
    search_mode: str = "hybrid"
    # #1076 SQ-P: the total counts semantic matches only inside the fused window ("about N").
    total_files_estimated: bool = False
    # How many of ``total_files`` the pages walk (``SEARCH_MAX_OVERFETCH`` caps it), and whether
    # that cap cut the list; the page then says so instead of capping in silence.
    reachable_files: int = 0
    results_capped: bool = False
    _fell_back_to_bm25: bool = False  # Internal flag — skip caching if True
