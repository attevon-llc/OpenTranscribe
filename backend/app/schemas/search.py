"""Pydantic schemas for search API responses."""

from pydantic import BaseModel
from pydantic import Field

# Source union (issue #760) — the REQUEST vocabulary for which fields/legs a
# search targets, and the same words `SearchHitSchema.match_sources` reports
# back. One parameter, closed vocabulary; the `include_*` prohibition on
# `SEARCH_RESULT_TYPES` below applies to this one too.
#
# `content`/`title`/`speaker` are FIELDS in the transcript leg's one query;
# `summary` is a separate OpenSearch leg (issue #963 rebuilt it onto the same
# index/RRF machinery as the transcript leg — it is no longer a slow Postgres
# FTS query, so unlike the original #760 plan it is included in the default
# selection below). Three field selectors and a leg, not four peers.
SEARCH_SOURCES = ("content", "title", "speaker", "summary")

#: Legacy `result_type` → source set. `transcripts` reproduces
#: `_get_search_fields`'s historical field list exactly, for byte-identical
#: back-compat when `sources` is not supplied.
RESULT_TYPE_TO_SOURCES: dict[str, frozenset[str]] = {
    "transcripts": frozenset({"content", "title", "speaker"}),
    "summaries": frozenset({"summary"}),
    "all": frozenset(SEARCH_SOURCES),
}


class QueryMatchItemSchema(BaseModel):
    """One word or phrase the query asks to find in a transcript (#1076 SQ-H)."""

    text: str
    phrase: bool = Field(False, description="A quoted phrase: its words must be adjacent")
    prefix: bool = Field(False, description="A `word*` prefix match (`text` has no `*`)")


class QueryMatchViewSchema(BaseModel):
    """What the parsed query looks for, so the in-file find bar matches by the results page's rules.

    ``include`` are the words and phrases to mark; ``exclude`` are the ``-word`` / ``-"phrase"``
    exclusions, which keep a segment from being a match. Produced by the one parser
    (``services/search/query_view``); the SPA never re-parses the query.
    """

    include: list[QueryMatchItemSchema] = Field(default_factory=list)
    exclude: list[QueryMatchItemSchema] = Field(default_factory=list)


class SearchCountResponse(BaseModel):
    """``GET /search/count``: matching chunks, and the parsed query the count was run for."""

    total: int
    query: QueryMatchViewSchema


class FileMatch(BaseModel):
    """One match of a query in a file, for the "show all matches" list (#1076 SQ-P)."""

    snippet: str = Field(..., description="Masked transcript excerpt; matches wrapped in <mark>")
    speaker: str
    start_time: float = Field(..., description="Seconds from the start of the recording")
    end_time: float
    chunk_index: int


class FileMatchPage(BaseModel):
    """One page of a file's matches, in time order, paged by an opaque cursor."""

    occurrences: list[FileMatch]
    total: int = Field(..., description="Matches in the file; the same on every page")
    next_cursor: str | None = Field(
        None,
        description=(
            "Opaque. Pass it back as `cursor` for the next page; null on the last page. "
            "A cursor for another query or file is a 400, an expired one a 410."
        ),
    )


# Neural Search Model Schemas


# Result-type union (issue #462) — one parameter, extended by later lanes.
# Do NOT add a second `include_*`-style flag next to this one — see
# `api/endpoints/search.py::search_transcripts`.
SEARCH_RESULT_TYPES = ("transcripts", "summaries", "all")


class SearchChunkingSettings(BaseModel):
    """The transcript chunk size in force and the limits an edit must stay inside (#566)."""

    target_words: int
    overlap_words: int
    default_target_words: int
    default_overlap_words: int
    target_words_min: int
    target_words_max: int
    overlap_words_min: int
    overlap_words_max: int


class SearchChunkingUpdate(BaseModel):
    """Both values, together: the overlap is only valid against its target."""

    target_words: int = Field(..., description="Words per chunk")
    overlap_words: int = Field(
        ..., description="Words shared between the pieces of a long speaker turn"
    )
