"""One call per engine role, each through the code path the app itself uses.

``engine_role_probe`` runs these. Nothing here builds a request the app does not build: the
embeddings go through the remote embedding provider the search indexer uses (the model id is
resolved the way ``services.embeddings.factory`` resolves it), the text roles through
``engine_client.text``, and the transcribe+diarize job through ``request_builder``,
``stream.consume_job`` and ``mapping.job_result_to_engine_result``, the chain
``tasks.transcription.engine_task`` runs. Each call returns a short detail string, or raises the
app's own typed error carrying the engine's text.
"""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path
from typing import Final

from app.core import chat_defaults
from app.core import redaction_defaults
from app.core.scratch_paths import resolve_engine_shared_volume_path
from app.engine_client import text as engine_text
from app.engine_client.client import get_client
from app.engine_client.http_auth import engine_secret
from app.engine_client.mapping import job_result_to_engine_result
from app.engine_client.progress import ProgressThrottle
from app.engine_client.request_builder import EngineJobInputs
from app.engine_client.request_builder import build_job_request
from app.engine_client.stream import consume_job
from app.services.embeddings import factory
from app.services.embeddings.types import PROVIDER_REMOTE

#: gRPC deadline of each text call; the probe's per-role budget is larger.
TEXT_TIMEOUT_S: Final = 20.0
#: Deadline of the one job; a 3 s clip is a fraction of it on a warm engine.
JOB_TIMEOUT_S: Final = 50.0

_SAMPLE = "Please call Jane Doe on 555-123-4567 or email jane.doe@example.com about the invoice."


def call_embeddings() -> str:
    """Embed one text with the remote provider and the model the search index uses.

    Returns:
        The model id and the vector size.

    Raises:
        EmbeddingProviderError: The server refused; the message carries its text.
    """
    spec = factory.spec_for(factory.active_catalog_model(), PROVIDER_REMOTE)
    vectors = factory.build_provider(PROVIDER_REMOTE, spec).embed_documents([_SAMPLE])
    if len(vectors) != 1:
        raise RuntimeError(f"embedded 1 text and received {len(vectors)} vectors")
    return f"{spec.model} {len(vectors[0])}d"


def call_rerank() -> str:
    """Score one (query, passage) pair with the chat reranker."""
    result = engine_text.rerank(
        chat_defaults.CHAT_RERANKER_MODEL,
        "who should be called about the invoice",
        [_SAMPLE],
        priority=engine_text.INTERACTIVE,
        timeout_s=TEXT_TIMEOUT_S,
    )
    if len(result.logits) != 1:
        raise RuntimeError(f"reranked 1 passage and received {len(result.logits)} logits")
    return f"{chat_defaults.CHAT_RERANKER_MODEL} rev {result.revision}"


def call_toxicity() -> str:
    """Score one text with the English toxicity classifier redaction uses."""
    model = redaction_defaults.REDACTION_TOXICITY_MODEL_EN
    result = engine_text.classify(
        model, [_SAMPLE], priority=engine_text.INTERACTIVE, timeout_s=TEXT_TIMEOUT_S
    )
    if not result.items or not result.items[0]:
        raise RuntimeError(f"{model} answered no label scores")
    return f"{model} {len(result.items[0])} labels"


def call_pii(*, ner: bool) -> str:
    """Run PII analysis; with ``ner`` the span model redaction's ``pii_use_gliner`` names.

    Raises:
        RuntimeError: The analysis found nothing in a text that holds an email address, so the
            analyzer did not run.
    """
    model = redaction_defaults.REDACTION_PII_GLINER_MODEL if ner else None
    result = engine_text.detect_pii(
        [_SAMPLE], ner_model_id=model, priority=engine_text.INTERACTIVE, timeout_s=TEXT_TIMEOUT_S
    )
    spans = result.items[0] if result.items else []
    if not spans:
        raise RuntimeError("PII analysis found no entity in a text holding an email address")
    return f"{len(spans)} entities, {result.revision}"


def call_transcribe_diarize(audio: Path) -> str:
    """Transcribe and diarize a short clip the way ``engine_task`` submits a file.

    The clip is staged on the engine's shared scratch volume (the handoff ``preprocess``
    uses) and removed afterwards.

    Args:
        audio: A 16 kHz mono WAV of a few seconds.

    Returns:
        Segment and speaker-turn counts.

    Raises:
        EngineError: The engine failed the job.
        RuntimeError: The job finished with no audio duration or no recognised segment.
    """
    # The engine parses job_id and file_ref as UUIDs (grpc/convert.rs `job_spec`).
    job_id = str(uuid.uuid4())
    staged = Path(resolve_engine_shared_volume_path()) / f"engine-role-probe-{job_id}.wav"
    os.makedirs(staged.parent, exist_ok=True)
    shutil.copyfile(audio, staged)
    try:
        client = get_client()
        request = build_job_request(
            EngineJobInputs(
                job_id=job_id,
                file_ref=job_id,
                owner_uuid=job_id,
                bucket="",
                key="",
                snapshot={"enable_diarization": True},
                family="whisper",
                scratch_path=str(staged),
            ),
            secret=engine_secret() or "",
            engine_features=client.capacity(),
        )
        job = consume_job(
            client,
            request,
            task_id=job_id,
            throttle=ProgressThrottle(lambda *_: None),
            timeout_s=JOB_TIMEOUT_S,
            cancelled=lambda _task_id: False,
            shutting_down=lambda: False,
        )
    finally:
        staged.unlink(missing_ok=True)
    # The transcript of an ASSIGNED job is in `assigned_segments`; `JobResult.segments` is empty.
    # Read it through the mapping the save path uses, not off the wire message.
    result = job_result_to_engine_result(job, task_id=job_id)
    if result.audio_duration_s <= 0 or not result.segments:
        raise RuntimeError(
            f"job finished with {result.audio_duration_s}s of audio and "
            f"{len(result.segments)} segments"
        )
    return f"{len(result.segments)} segments, {len(result.diarize_records)} speaker turns"
