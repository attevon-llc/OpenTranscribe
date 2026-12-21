"""The search embedder's ``tokenizer.json``, read from the engine's verified model set.

The engine serves ``/v1/embeddings`` from a pinned model set (``engine/models/manifest.toml``),
and ``ot-engine models verify`` records the sha256 of every file of it in
``<models root>/engine-provision.json`` (``engine/crates/ot-engine-server/src/models/provision.rs``).
That set holds the exact ``tokenizer.json`` the engine embeds with, so it is the one source the
backend's window truncation and the vector-space fingerprint read: no second copy is downloaded
into the Hugging Face cache, and an air-gapped install needs nothing beyond the engine's models.

The copy is used only when the engine's own record names it and the file's sha256 equals the
recorded one; any other state (no record, another revision, a changed file) returns ``None`` and
the caller falls back to the Hugging Face cache or Hub, where a failure stays visible.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from app.core.constants import local_models

logger = logging.getLogger(__name__)

#: The provisioning record ``ot-engine models verify`` writes under the models root.
PROVISION_MARKER: Final = "engine-provision.json"
TOKENIZER_FILE: Final = "tokenizer.json"

#: Hugging Face repository -> the engine model set that pins it. Every set's ``dir`` is its name,
#: and its files are ``<root>/<set>/<revision>/<name>`` (``test_engine_tokenizer.py`` checks both
#: against the manifest). ``scripts/lib/search-tokenizer.sh`` checks the same sets in an offline
#: package.
ENGINE_TOKENIZER_SETS: Final[dict[str, str]] = {
    "sentence-transformers/all-MiniLM-L6-v2": "embed-minilm-l6",
}


@dataclass(frozen=True)
class VerifiedTokenizer:
    """A ``tokenizer.json`` whose bytes match the engine's verification record.

    Attributes:
        text: The file's content, read once (what was hashed is what is parsed).
        sha256: Its lower-case hex sha256.
        revision: The set's pinned revision.
    """

    text: str
    sha256: str
    revision: str


def _record(root: Path, set_name: str) -> dict[str, object] | None:
    try:
        marker = json.loads((root / PROVISION_MARKER).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("Engine provisioning record under %s is unreadable", root, exc_info=True)
        return None
    sets = marker.get("sets") if isinstance(marker, dict) else None
    entry = sets.get(set_name) if isinstance(sets, dict) else None
    return entry if isinstance(entry, dict) else None


def engine_tokenizer(
    model: str, revision: str | None, *, root: Path | str | None = None
) -> VerifiedTokenizer | None:
    """The engine's verified ``tokenizer.json`` for ``model`` at ``revision``, or None.

    Args:
        model: Hugging Face repository id (what a server's ``/info`` names).
        revision: The served revision; None means the engine's pinned one.
        root: The engine's models root; None is the mounted one
            (``local_models.ENGINE_MODELS_ROOT``).

    Returns:
        The file's content and hash, or None when the engine holds no verified copy of it.
    """
    set_name = ENGINE_TOKENIZER_SETS.get(model)
    if set_name is None:
        return None
    root = Path(local_models.ENGINE_MODELS_ROOT if root is None else root)
    entry = _record(root, set_name)
    if entry is None:
        return None
    pinned = entry.get("revision")
    files = entry.get("files")
    expected = files.get(TOKENIZER_FILE) if isinstance(files, dict) else None
    if not isinstance(pinned, str) or not isinstance(expected, str):
        return None
    if revision is not None and revision != pinned:
        return None
    path = root / set_name / pinned / TOKENIZER_FILE
    try:
        data = path.read_bytes()
    except OSError:
        logger.warning("Engine set %s is recorded as verified but %s is unreadable", set_name, path)
        return None
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected:
        logger.error(
            "%s does not match the engine's verification record (sha256 %s, recorded %s); "
            "run `ot-engine models verify --set %s`",
            path,
            digest,
            expected,
            set_name,
        )
        return None
    return VerifiedTokenizer(text=data.decode("utf-8"), sha256=digest, revision=pinned)
