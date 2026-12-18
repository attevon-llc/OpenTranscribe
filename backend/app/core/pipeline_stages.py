"""The pipeline stages a reprocess can name: the one definition of the vocabulary.

The reprocess API's request schema, the per-stage dispatchers
(``api/endpoints/files/reprocess_dispatch.py``) and the stage-sets the routes ask about
(``MEDIA_REQUIRING_STAGES``) all derive from here, so a stage added in one place cannot be
missing from another. ``speaker_clustering`` was handled by the dispatcher and the downstream
stage while the API's hand-written ``Literal`` refused it (E-3); a completeness test
(``tests/unit/transcription/test_reprocess_stage_registry.py``) now fails if a member has no handler.
"""

import enum


class ReprocessStage(enum.StrEnum):
    """A pipeline stage a ``POST /files/{uuid}/reprocess`` request may select.

    Member order is the order the API schema lists them in.
    """

    TRANSCRIPTION = "transcription"
    REDIARIZE = "rediarize"
    SEARCH_INDEXING = "search_indexing"
    ANALYTICS = "analytics"
    SPEAKER_LLM = "speaker_llm"
    SPEAKER_CLUSTERING = "speaker_clustering"
    SUMMARIZATION = "summarization"
    TOPIC_EXTRACTION = "topic_extraction"


#: Stages whose rework needs the ORIGINAL MEDIA, and which delete what they are about to
#: regenerate: ``transcription`` re-runs ASR (clearing segments, speakers and analytics) and
#: ``rediarize`` re-runs diarization (clearing speakers). Every other stage is derived from
#: the transcript alone and is reproducible with no media at all, so a missing object is no
#: reason to refuse one. A full reprocess (no stages) always includes transcription.
MEDIA_REQUIRING_STAGES = frozenset({ReprocessStage.TRANSCRIPTION, ReprocessStage.REDIARIZE})

#: What a file with NO media (an imported transcript) cannot run: the two stages above, plus the
#: two that read the recording's audio or voiceprints. ``speaker_llm`` is here because its
#: pipeline chains from speaker attributes, which need audio (plan section 12.5).
MEDIA_LESS_REFUSED_STAGES = MEDIA_REQUIRING_STAGES | {
    ReprocessStage.SPEAKER_LLM,
    ReprocessStage.SPEAKER_CLUSTERING,
}
