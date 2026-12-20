"""A scope stores recording and collection uuids in one spelling (issue #1213).

An erasure finds the scopes that name a recording by exact JSONB match on the lower-case text,
so a scope written with an upper-case uuid would have outlived the recording it names.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.chat import ChatScope

UPPER = "019F294E-E5DD-7000-A43C-CE30604F0787"


def test_file_and_collection_uuids_are_stored_lower_case():
    scope = ChatScope(file_uuids=[UPPER], collection_uuids=[UPPER])

    assert scope.file_uuids == [UPPER.lower()]
    assert scope.collection_uuids == [UPPER.lower()]
    assert scope.model_dump()["file_uuids"] == [UPPER.lower()]


def test_a_malformed_uuid_is_still_refused():
    with pytest.raises(ValidationError):
        ChatScope(file_uuids=["not-a-uuid"])
