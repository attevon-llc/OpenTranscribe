"""Walk a cursor-paged service function to its end, keeping each page."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any


def walk_pages[T](
    fetch: Callable[[str | None], tuple[list[T], str | None]], max_pages: int = 20
) -> tuple[list[list[T]], list[str | None]]:
    """Call ``fetch(cursor)`` from the first page until no next cursor comes back.

    Returns the pages and the cursor each one handed out, so a test can assert the page
    sizes, the order across pages (no skip, no repeat) and that the last cursor is ``None``.
    """
    pages: list[list[T]] = []
    cursors: list[str | None] = []
    cursor: str | None = None
    for _ in range(max_pages):
        rows, cursor = fetch(cursor)
        pages.append(rows)
        cursors.append(cursor)
        if cursor is None:
            break
    return pages, cursors


def api_rows(
    client: Any,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    items: str = "items",
) -> list[dict[str, Any]]:
    """Every row of a cursor-paged ``GET path``, walked from the first page to the last.

    Each page must answer 200; the walk must end on a ``None`` cursor, so a list cut off by
    ``max_pages`` fails here instead of reading as a short list.
    """

    def fetch(cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
        query = dict(params or {}, **({"cursor": cursor} if cursor else {}))
        response = client.get(path, params=query, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        return body[items], body["next_cursor"]

    pages, cursors = walk_pages(fetch)
    assert cursors[-1] is None, f"GET {path} still had a next page after {len(pages)} pages"
    return [row for page in pages for row in page]


#: The seed size and page size of the keyset paging tests: 25 rows at ``limit=10`` is three pages.
SEEDED = 25
LIMIT = 10
PAGE_SIZES = [LIMIT, LIMIT, SEEDED - 2 * LIMIT]
#: Far enough ahead that seeded rows lead every newest-first list of a used database.
AHEAD = datetime.now(UTC) + timedelta(days=3650)
#: ``parametrize`` arguments for "every row has its own timestamp" and "all rows share one".
TIED = [False, True]
TIED_IDS = ["distinct", "tied"]


def stamp(n: int, tied: bool) -> datetime:
    """The time of the ``n``-th seeded row: one shared instant when ``tied``, else a minute apart."""
    return AHEAD if tied else AHEAD + timedelta(minutes=n)


def assert_exact(pages: list[list], cursors: list[str | None], expected: list) -> None:
    """Pages of 10, 10 and 5; the last cursor is ``None``; the flattened rows equal ``expected``."""
    assert [len(p) for p in pages] == PAGE_SIZES
    assert [c is None for c in cursors] == [False, False, True]
    assert [x for page in pages for x in page] == expected
