"""A watch source's import counts, read through the API."""

from __future__ import annotations

import requests

from .target import AppTarget


def source_stats(target: AppTarget, token: str, source: str) -> dict[str, int]:
    """Import-status counts of a source: total, imported, skipped, error, pending, waiting."""
    r = requests.get(
        f'{target.api_url}/api/watch-sources/{source}/files/stats',
        headers={'Authorization': f'Bearer {token}'},
        timeout=30,
    )
    r.raise_for_status()
    doc: dict[str, int] = r.json()
    return doc
