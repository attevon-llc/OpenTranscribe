"""MIRACL as an injectable corpus: the anchor for non-English retrieval claims (#453).

18 languages, Apache-2.0, human pooled judgements with explicit negatives. See
:mod:`.passage` for the one-passage-per-file design.
"""

from __future__ import annotations

from app.scripts.corpus_injection.adapters.passage import DEFAULT_QUERY_COUNT
from app.scripts.corpus_injection.adapters.passage import PassageCorpusAdapter
from app.scripts.corpus_injection.model import CorpusInfo

__all__ = ["DEFAULT_QUERY_COUNT", "MiraclAdapter"]


class MiraclAdapter(PassageCorpusAdapter):
    """One MIRACL language."""

    key = "miracl"
    layout_name = "MIRACL"
    cache_env = "MIRACL_SUBSET_CACHE"

    def __init__(self, root, language: str = "es", **kwargs) -> None:
        super().__init__(root, language, **kwargs)

    def describe(self) -> CorpusInfo:
        return CorpusInfo(
            key="miracl",
            name=f"MIRACL v1.0 ({self.language})",
            version="1.0",
            # Tier A: Apache-2.0 topics/qrels over CC BY-SA Wikipedia passages.
            license_tier="A",
            root=str(self.root),
            citation="Zhang et al., MIRACL: A Multilingual Retrieval Dataset (2023)",
        )
