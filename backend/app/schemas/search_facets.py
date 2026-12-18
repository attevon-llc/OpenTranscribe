"""Wire shape of ``GET /api/search/facets`` (#1076 SQ-F)."""

from pydantic import BaseModel
from pydantic import Field


class FacetBucket(BaseModel):
    """One facet value and the number of distinct FILES (not chunks) that carry it."""

    key: str = Field(..., description="Facet value (speaker, tag, language, file type or month)")
    count: int = Field(..., ge=0, description="Distinct matching files")


class CollectionFacetBucket(BaseModel):
    """One collection with the number of matching results."""

    uuid: str = Field(..., description="Collection public UUID, what `collection_uuid` takes")
    name: str
    count: int = Field(..., ge=0, description="Distinct matching files")


class SearchFacets(BaseModel):
    """File counts per facet for the current query, within the caller's own scope.

    Counts are over the keyword matches of the query (an empty query counts every visible
    file); semantic-only matches are not counted.
    """

    speakers: list[FacetBucket]
    tags: list[FacetBucket]
    languages: list[FacetBucket]
    file_types: list[FacetBucket]
    collections: list[CollectionFacetBucket]
    dates: list[FacetBucket] = Field(..., description="Monthly histogram; key is ISO month start")
