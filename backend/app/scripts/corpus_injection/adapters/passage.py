"""Shared base for passage-retrieval corpora: one passage per file, one turn per passage.

MIRACL, Mr. TyDi and CIRAL all judge whole passages ("docid X is relevant to query Y").
Writing each passage as a one-turn file makes a passage judgement exactly
``GoldSpan(uuid, 0, 0)``, so the harness keeps ONE overlap rule. Timing stays synthetic: a
passage has no recording, speaker or duration, so these files must never feed a duration,
latency or diarization metric. The subset is bounded and cached by
:func:`tests.eval.harness.passage_sets.build_subset`.
"""

from __future__ import annotations

import os
from pathlib import Path

from app.scripts.corpus_injection.adapters.base import CorpusAdapter
from app.services.transcript_import.model import MeetingDoc
from app.services.transcript_import.model import Turn

#: Speaker label for a passage; a constant keeps speaker-scoped paths well-defined.
_SPEAKER = "Passage"

#: Dev queries whose judged passages get injected: enough to measure, small to build.
DEFAULT_QUERY_COUNT = 200


class PassageCorpusAdapter(CorpusAdapter):
    """One language of a passage corpus, as injectable one-passage documents."""

    #: Layout attribute name on ``tests.eval.harness.passage_sets``, e.g. ``"MIRACL"``.
    layout_name: str = ""
    #: Env var that relocates the subset cache.
    cache_env: str = ""

    def __init__(
        self,
        root: Path,
        language: str,
        *,
        query_count: int = DEFAULT_QUERY_COUNT,
        split: str = "dev",
        cache_dir: Path | None = None,
    ) -> None:
        """Read a passage corpus under ``root`` for ``language``."""
        super().__init__(root)
        self.language = language
        self.query_count = query_count
        self.split = split
        self._cache_dir = cache_dir or Path(
            os.environ.get(self.cache_env, str(root / f".{self.key}-subsets"))
        )
        self._passages: dict | None = None

    def _load_subset(self) -> dict:
        """Passages for this language, built once and cached."""
        if self._passages is None:
            # Lazy: the harness lives under tests/ and the injector must stay importable
            # in a container that ships no test tree.
            from tests.eval.harness import passage_sets

            _, _, self._passages = passage_sets.build_subset(
                getattr(passage_sets, self.layout_name),
                self.root,
                self.language,
                query_count=self.query_count,
                split=self.split,
                cache_dir=self._cache_dir,
            )
        return self._passages

    def meeting_ids(self) -> list[str]:
        """Sorted docids: the uuid assignment order must be stable across injections."""
        return sorted(self._load_subset())

    def load(self, meeting_id: str) -> MeetingDoc:
        """One passage as a single-turn document.

        The passage title is the document title, not part of the text: the chunk index
        embeds the title in its contextualization header, so the body stays what the
        gold judgement is about.
        """
        passage = self._load_subset()[meeting_id]
        return MeetingDoc(
            corpus=self.key,
            meeting_id=meeting_id,
            title=passage.title or meeting_id,
            language=self.language,
            turns=[Turn(turn_index=0, speaker=_SPEAKER, text=passage.text)],
            extra={
                f"{self.key}_docid": passage.docid,
                f"{self.key}_language": self.language,
                f"{self.key}_split": self.split,
            },
        )
