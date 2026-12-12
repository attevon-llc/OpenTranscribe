"""Walk a keyset-paged API list with a write between two pages (the OFFSET failure mode).

``OFFSET`` paging counts rows: a row inserted before the boundary after page 1 was read pushes
the last row of page 1 onto page 2 (a repeat), a row deleted pulls the first row of page 2 onto
page 1 (a skip). A keyset page is "the rows after this one" and cannot do either. Every family's
correctness test drives its route through :func:`walk_pages` and asserts the walk returned each
pre-existing row exactly once. Against an OFFSET route the same test is red: the route ignores
``cursor`` and serves page 1 again, or repeats the shifted row.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

#: A walk longer than this is a cursor that never ends (a bug, not a big list).
MAX_PAGES = 50

Fetch = Callable[[str | None], tuple[list[Any], str | None]]


def walk_pages(fetch: Fetch, *, between: Callable[[], object] | None = None) -> list[Any]:
    """Every key ``fetch`` returns, page by page; ``between`` runs once after the first page."""
    keys, cursor = fetch(None)
    seen = list(keys)
    if between is not None:
        between()
    pages = 1
    while cursor:
        keys, cursor = fetch(cursor)
        seen.extend(keys)
        pages += 1
        assert pages <= MAX_PAGES, "the cursor never reached the end of the list"
    return seen


def api_fetch(
    client: Any,
    path: str,
    *,
    params: dict[str, Any],
    headers: dict[str, str] | None = None,
    items: str = "items",
    key: str = "uuid",
) -> Fetch:
    """A :data:`Fetch` over ``GET path``: the ``key`` of each of ``items`` and ``next_cursor``."""

    def fetch(cursor: str | None) -> tuple[list[Any], str | None]:
        query = dict(params, **({"cursor": cursor} if cursor else {}))
        response = client.get(path, params=query, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        return [row[key] for row in body[items]], body["next_cursor"]

    return fetch


def assert_each_once(seen: list[Any], expected: set[Any]) -> None:
    """``seen`` holds every key of ``expected`` exactly once (and nothing else)."""
    repeated = sorted({k for k in seen if seen.count(k) > 1}, key=str)
    assert not repeated, f"rows repeated across pages: {repeated}"
    assert set(seen) == expected, (
        f"missing {sorted(expected - set(seen), key=str)}, extra {sorted(set(seen) - expected, key=str)}"
    )
