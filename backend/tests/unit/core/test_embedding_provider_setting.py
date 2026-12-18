"""``SEARCH_EMBEDDING_PROVIDER`` accepts only providers that exist (#1232, owner ruling D21).

PyTorch leaves the images in v0.8.0, so there is no in-process ``local`` provider: an embedding
server on this host or compose network is ``remote`` with a loopback/compose URL, which the
egress guard accepts. A leftover ``local`` must fail at startup, not fall back silently.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.settings.settings_search import SearchSettings


@pytest.mark.parametrize("value", ["opensearch", "remote", " Remote "])
def test_known_providers_are_accepted_and_normalized(value: str) -> None:
    assert SearchSettings(SEARCH_EMBEDDING_PROVIDER=value).SEARCH_EMBEDDING_PROVIDER in {
        "opensearch",
        "remote",
    }


@pytest.mark.parametrize("value", ["local", "app", "tei", ""])
def test_unknown_providers_are_refused(value: str) -> None:
    with pytest.raises(ValidationError, match="SEARCH_EMBEDDING_PROVIDER"):
        SearchSettings(SEARCH_EMBEDDING_PROVIDER=value)
