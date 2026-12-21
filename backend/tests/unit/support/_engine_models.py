"""A scratch engine models directory holding the search embedder's verified tokenizer.

The layout ``ot-engine models verify`` leaves: ``<root>/<set>/<revision>/tokenizer.json`` and a
pretty-printed ``engine-provision.json`` recording its sha256. Used by the offline package and
installer tests, which check that layout with ``scripts/lib/search-tokenizer.sh``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

SEARCH_SET = "embed-minilm-l6"
SEARCH_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"


def provision_search_tokenizer(root: Path, *, data: bytes = b'{"version": "1.0"}\n') -> Path:
    """Write a verified search tokenizer under ``root``; returns the tokenizer's path."""
    folder = root / SEARCH_SET / SEARCH_REVISION
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "tokenizer.json").write_bytes(data)
    marker = {
        "schema": 1,
        "sets": {
            "diar": {"revision": "abc", "files": {"tokenizer.json": "0" * 64}},
            SEARCH_SET: {
                "revision": SEARCH_REVISION,
                "manifest_digest": "1" * 64,
                "verified_at": 1,
                "files": {
                    "config.json": "2" * 64,
                    "tokenizer.json": hashlib.sha256(data).hexdigest(),
                },
            },
        },
    }
    (root / "engine-provision.json").write_text(json.dumps(marker, indent=2) + "\n")
    return folder / "tokenizer.json"
