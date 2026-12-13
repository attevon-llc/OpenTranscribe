"""Walk a cursor-paged service function to its end, keeping each page."""

from __future__ import annotations

from collections.abc import Callable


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
