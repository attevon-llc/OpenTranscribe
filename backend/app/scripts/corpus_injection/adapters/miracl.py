"""MIRACL as an injectable corpus: the anchor for non-English retrieval claims (#453).

18 languages, Apache-2.0, human pooled judgements with explicit negatives. See
:mod:`.passage` for the one-passage-per-file design.
"""

from __future__ import annotations

from pathlib import Path

from app.scripts.corpus_injection.adapters.passage import DEFAULT_QUERY_COUNT
from app.scripts.corpus_injection.adapters.passage import PassageCorpusAdapter
from app.scripts.corpus_injection.model import CorpusInfo

__all__ = ["DEFAULT_QUERY_COUNT", "MiraclAdapter"]


class MiraclAdapter(PassageCorpusAdapter):
    """One MIRACL language."""

    key = "miracl"
    layout_name = "MIRACL"
    cache_env = "MIRACL_SUBSET_CACHE"

    def __init__(
        self,
        root: Path,
        language: str = "es",
        *,
        query_count: int = DEFAULT_QUERY_COUNT,
        split: str = "dev",
        cache_dir: Path | None = None,
    ) -> None:
        """Read the MIRACL corpus under ``root`` for ``language``."""
        super().__init__(root, language, query_count=query_count, split=split, cache_dir=cache_dir)

    def describe(self) -> CorpusInfo:
        """Identify this copy of the MIRACL corpus."""
        return CorpusInfo(
            key="miracl",
            name=f"MIRACL v1.0 ({self.language})",
            version="1.0",
            # Tier A: Apache-2.0 topics/qrels over CC BY-SA Wikipedia passages.
            license_tier="A",
            root=str(self.root),
            citation="Zhang et al., MIRACL: A Multilingual Retrieval Dataset (2023)",
        )
