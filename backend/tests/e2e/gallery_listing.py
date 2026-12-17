"""The gallery's file listing as an oracle for its selection-dependent controls.

A control such as Cancel Processing is enabled from the files the gallery loaded, so a test
must judge it against THAT listing (the server's answer, read off the page's own response),
not against a later API read: on a shared stack a sibling worker's file can leave
``processing`` between the gallery's load and the read (wave W0 run 3).
"""

from __future__ import annotations

import re
from collections.abc import Callable

import requests
from playwright.sync_api import Page
from playwright.sync_api import Response

#: Statuses the backend considers "work in flight", i.e. the states Cancel Processing
#: exists to act on. Named rather than inlined so the test and any future sibling agree,
#: and so a new pipeline state is a one-line change instead of a silent miss.
ACTIVE_PIPELINE_STATUSES = frozenset({"pending", "processing", "orphaned"})

#: The query the gallery lists files with (``routes/+page.svelte``). ``limit`` is capped at
#: 100 by the endpoint (measured: 200 is a 422).
GALLERY_LIST_PARAMS = {
    "limit": "100",
    "sort_by": "upload_time",
    "sort_order": "desc",
    "ownership": "all",
    "hidden": "exclude",
}
_GALLERY_LIST_URL = re.compile(r"/api/files\?")


def active_statuses(items: list[dict]) -> list[str]:
    """The active-pipeline states among ``items`` (an ``/api/files`` page), sorted.

    The payload is ``{"items": [...], "total": N, ...}``, not a bare list and not ``files``;
    either mistake yields an empty list, i.e. a confident wrong expectation, hence the guard.
    """
    assert items, (
        "the gallery reports no files, so 'select all' selected nothing and this "
        "assertion would hold vacuously"
    )
    return sorted(
        {str(f.get("status")) for f in items if str(f.get("status")) in ACTIVE_PIPELINE_STATUSES}
    )


def api_active_statuses(backend_url: str, token: str) -> list[str]:
    """The active-pipeline states of the gallery's library now, per the API."""
    resp = requests.get(
        f"{backend_url}/api/files",
        params=GALLERY_LIST_PARAMS,
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )
    assert resp.status_code == 200, (
        f"could not read file statuses: {resp.status_code} {resp.text[:200]}"
    )
    return active_statuses(resp.json()["items"])


def gallery_listings_during(page: Page, action: Callable[[], None]) -> list[dict]:
    """Run ``action``; return every ``/api/files`` listing the page received meanwhile.

    The last one is what the gallery shows: a websocket-driven refetch replaces the first.
    """
    listings: list[dict] = []

    def _keep(response: Response) -> None:
        if response.request.method == "GET" and _GALLERY_LIST_URL.search(response.url):
            listings.append(response.json())

    page.on("response", _keep)
    try:
        action()
    finally:
        page.remove_listener("response", _keep)
    assert listings, "the gallery rendered files without an /api/files listing"
    return listings
