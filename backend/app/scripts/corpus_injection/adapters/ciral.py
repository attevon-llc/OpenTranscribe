"""CIRAL as an injectable corpus: African-language news retrieval (#1076 SQ-E).

Hausa, Somali, Swahili and Yoruba; Apache-2.0 per the NAS manifest (Tier A). See
:mod:`.passage` for the one-passage-per-file design.
"""

from __future__ import annotations

from app.scripts.corpus_injection.adapters.passage import PassageCorpusAdapter
from app.scripts.corpus_injection.model import CorpusInfo


class CiralAdapter(PassageCorpusAdapter):
    """One CIRAL language (spelled out: ``hausa``, ``yoruba``, ...)."""

    key = "ciral"
    layout_name = "CIRAL"
    cache_env = "CIRAL_SUBSET_CACHE"

    def __init__(self, root, language: str = "hausa", **kwargs) -> None:
        super().__init__(root, language, **kwargs)

    def describe(self) -> CorpusInfo:
        return CorpusInfo(
            key="ciral",
            name=f"CIRAL v1.0 ({self.language})",
            version="1.0",
            license_tier="A",
            root=str(self.root),
            citation="Adeyemi et al., CIRAL: Cross-lingual IR for African Languages (2024)",
        )
