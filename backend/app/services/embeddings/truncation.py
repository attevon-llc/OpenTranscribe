"""Client-side window truncation, so app providers embed what OpenSearch embeds (#1232).

OpenSearch's catalog model embeds the first 128 tokens, ``[CLS]``/``[SEP]`` included
(``ingest_artifacts/sizing.py``). TEI and sentence-transformers truncate at the model's own
maximum (256 for all-MiniLM-L6-v2), so without this every chunk longer than ~92 words would
embed a different text and parity would fail for most of the corpus.

The cut is made on the ORIGINAL string at the end offset of the last kept content token
(``tokenizers`` offsets map back through normalization). WordPiece is greedy longest-match
within a word, and every kept piece ends at or before the cut, so re-encoding the prefix gives
the same pieces, even when the cut falls inside a word. Decoding token ids back to text would
not: it lowercases, strips accents and re-spaces punctuation.
"""

from __future__ import annotations

import logging

from tokenizers import Tokenizer

from .engine_tokenizer import engine_tokenizer

logger = logging.getLogger(__name__)

#: Bounds a stalled Hub round trip (a model the engine does not pin); the file is ~700 KB.
_TOKENIZER_LOAD_TIMEOUT_S = 30.0


class WindowTruncator:
    """Cut text to the prefix a ``window_tokens`` model would embed."""

    def __init__(self, tokenizer: Tokenizer, window_tokens: int) -> None:
        """Build a truncator.

        Args:
            tokenizer: The model's tokenizer, with its post-processor (special tokens).
            window_tokens: Total tokens embedded, special tokens included.

        Raises:
            ValueError: The window leaves no room for content.
        """
        self._special = tokenizer.num_special_tokens_to_add(is_pair=False)
        if window_tokens <= self._special:
            raise ValueError(
                f"window_tokens={window_tokens} leaves no content tokens after "
                f"{self._special} special tokens"
            )
        # A model's tokenizer.json can carry fixed padding and truncation (all-MiniLM-L6-v2:
        # padding.length=128), which ``from_pretrained`` keeps. Padded, every text counts as
        # over budget and the cut lands on a pad token's (0, 0) offset, i.e. ``""`` (#1232).
        # The count must be the text's own pieces, so both are disabled on a private copy.
        own = Tokenizer.from_str(tokenizer.to_str())
        own.no_padding()
        own.no_truncation()
        self._tokenizer = own
        self._budget = window_tokens - self._special

    def truncate(self, text: str) -> str:
        """Return the prefix of ``text`` whose encoding is the model's window.

        Args:
            text: Text as it would be sent to the embedding model.

        Returns:
            ``text`` unchanged when it fits, else its window prefix.
        """
        encoding = self._tokenizer.encode(text, add_special_tokens=False)
        if len(encoding.ids) <= self._budget:
            return text
        _, end = encoding.offsets[self._budget - 1]
        return text[:end]

    def truncate_all(self, texts: list[str]) -> list[str]:
        """:meth:`truncate` over a batch."""
        return [self.truncate(t) for t in texts]


def load_tokenizer(model: str, revision: str | None) -> Tokenizer:
    """Load the model's ``tokenizer.json``: the engine's verified copy, else the HF cache or Hub.

    The engine's set (``engine_tokenizer.py``) is the file the engine embeds with, and the only
    source an air-gapped install has. Another model or revision falls back to the Hub, honouring
    ``HF_HUB_OFFLINE`` and bounding a stalled round trip, the same way the rest of the app loads
    models (``app/utils/hf_hub_offline.py``).
    """
    verified = engine_tokenizer(model, revision)
    if verified is not None:
        return Tokenizer.from_str(verified.text)

    from app.utils.hf_hub_offline import force_offline_if_requested
    from app.utils.hf_hub_offline import load_with_timeout

    def _load() -> Tokenizer:
        with force_offline_if_requested():
            return Tokenizer.from_pretrained(model, revision=revision or "main")

    return load_with_timeout(_load, timeout=_TOKENIZER_LOAD_TIMEOUT_S, label=f"{model} tokenizer")


def tokenizer_sha256(model: str, revision: str | None) -> str | None:
    """sha256 of the model's ``tokenizer.json`` (the tokenizer half of a space fingerprint).

    ``None`` when the file cannot be fetched or read: the identity is then unpinned on that
    field (``space.SpaceIdentity.matches``), never guessed. The engine's verified copy is hashed
    first, so an online and an air-gapped install fingerprint the same space alike.
    """
    verified = engine_tokenizer(model, revision)
    if verified is not None:
        return verified.sha256

    import hashlib
    from pathlib import Path

    from huggingface_hub import hf_hub_download

    from app.utils.hf_hub_offline import force_offline_if_requested
    from app.utils.hf_hub_offline import hf_offline_requested
    from app.utils.hf_hub_offline import load_with_timeout

    def _fetch() -> str:
        with force_offline_if_requested():
            path = hf_hub_download(
                model,
                "tokenizer.json",
                revision=revision or "main",
                local_files_only=hf_offline_requested(),
            )
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    try:
        return load_with_timeout(
            _fetch, timeout=_TOKENIZER_LOAD_TIMEOUT_S, label=f"{model} tokenizer hash"
        )
    except (OSError, ValueError, TimeoutError):
        # Hub errors, a missing cache entry (both OSError/ValueError families) and a stalled
        # round trip leave the field unpinned and visible in the log, never guessed.
        logger.warning(
            "No tokenizer hash for %s; its space is unpinned on it", model, exc_info=True
        )
        return None
