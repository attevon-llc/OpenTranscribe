"""Mr. TyDi as an injectable corpus: 11 typologically diverse languages (#1076 SQ-E).

Apache-2.0 judgements over CC BY-SA Wikipedia passages: Tier A, publishable with
attribution. See :mod:`.passage` for the one-passage-per-file design.
"""

from __future__ import annotations

from pathlib import Path

from app.scripts.corpus_injection.adapters.passage import DEFAULT_QUERY_COUNT
from app.scripts.corpus_injection.adapters.passage import PassageCorpusAdapter
from app.scripts.corpus_injection.model import CorpusInfo


class MrTydiAdapter(PassageCorpusAdapter):
    """One Mr. TyDi language (spelled out: ``arabic``, ``swahili``, ...)."""

    key = "mrtydi"
    layout_name = "MRTYDI"
    cache_env = "MRTYDI_SUBSET_CACHE"

    def __init__(
        self,
        root: Path,
        language: str = "arabic",
        *,
        query_count: int = DEFAULT_QUERY_COUNT,
        split: str = "dev",
        cache_dir: Path | None = None,
    ) -> None:
        """Read the Mr. TyDi corpus under ``root`` for ``language``."""
        super().__init__(root, language, query_count=query_count, split=split, cache_dir=cache_dir)

    def describe(self) -> CorpusInfo:
        """Identify this copy of the Mr. TyDi corpus."""
        return CorpusInfo(
            key="mrtydi",
            name=f"Mr. TyDi v1.1 ({self.language})",
            version="1.1",
            license_tier="A",
            root=str(self.root),
            citation="Zhang et al., Mr. TyDi: A Multi-lingual Benchmark for Dense Retrieval (2021)",
        )
