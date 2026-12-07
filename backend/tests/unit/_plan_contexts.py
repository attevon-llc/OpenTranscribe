"""Real pipeline plans for stage tests (issue #1225).

Every pipeline stage reads what to run from ``context["pipeline_plan"]``, which dispatch
computes with the REAL resolver. Tests build it the same way, through
:func:`resolve_pipeline_plan`, so a stage test can never run against a plan shape the
resolver would not produce.
"""

from __future__ import annotations

from typing import Any

from app.services.pipeline_plan import DiarizerConfigInfo
from app.services.pipeline_plan import PipelinePlan
from app.services.pipeline_plan import PlanInputs
from app.services.pipeline_plan import resolve_pipeline_plan

_ALL = frozenset({"min", "max", "num"})

#: Transcription profiles, by what matters to the stages.
TRANSCRIPTION: dict[str, dict[str, Any]] = {
    "local_gpu": {
        "asr_provider": "local",
        "asr_model": "large-v3-turbo",
        "asr_returns_speakers": True,
        "asr_speaker_hints": _ALL,
        "asr_timing": "word",
    },
    #: A cloud default with a per-file lightweight model: the file is transcribed on this
    #: server's engine, whatever the user's provider.
    "fast_model": {
        "asr_provider": "deepgram",
        "asr_model": "nova-3",
        "asr_returns_speakers": False,
        "asr_speaker_hints": frozenset(),
        "asr_timing": "word",
        "per_file_local_model": "tiny",
    },
    "cloud_speakers": {
        "asr_provider": "deepgram",
        "asr_model": "nova-3",
        "asr_returns_speakers": True,
        "asr_speaker_hints": frozenset(),
        "asr_timing": "word",
    },
    "cloud_text_word": {
        "asr_provider": "deepgram",
        "asr_model": "nova-3",
        "asr_returns_speakers": False,
        "asr_speaker_hints": frozenset(),
        "asr_timing": "word",
    },
    "cloud_text_segment": {
        "asr_provider": "openai",
        "asr_model": "whisper-1",
        "asr_returns_speakers": False,
        "asr_speaker_hints": frozenset(),
        "asr_timing": "segment",
    },
}


#: Another saved provider used for speakers (``asr_config``, #1226): Gladia, a vendor no
#: transcription profile above uses, so the plan never folds it into "its own speakers".
SPEAKER_CONFIG = DiarizerConfigInfo(
    provider="gladia",
    model="standard",
    uuid="22222222-2222-2222-2222-222222222222",
    returns_speakers=True,
    speaker_hints=frozenset(),
)


def make_plan(
    transcription: str = "local_gpu",
    source: str = "provider",
    *,
    deployment_mode: str = "full",
    has_pyannote_key: bool = True,
    diarization_config: DiarizerConfigInfo | None = None,
) -> PipelinePlan:
    """The plan the resolver produces for one matrix cell."""
    return resolve_pipeline_plan(
        PlanInputs(
            deployment_mode=deployment_mode,
            asr_config_uuid=None,
            diarization_source=source,
            has_pyannote_key=has_pyannote_key,
            pyannote_model="precision-3" if source == "pyannote" else None,
            diarization_config=(
                (diarization_config or SPEAKER_CONFIG) if source == "asr_config" else None
            ),
            **TRANSCRIPTION[transcription],
        )
    )


def plan_context(transcription: str = "local_gpu", source: str = "provider", **kwargs) -> dict:
    """``make_plan(...).to_context()`` — what dispatch puts in ``preprocess_context``."""
    return make_plan(transcription, source, **kwargs).to_context()
