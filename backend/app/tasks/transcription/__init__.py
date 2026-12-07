"""
Transcription module for OpenTranscribe.

Pipeline tasks (3-stage Celery chain):
- preprocess.py: CPU task — download, FFmpeg audio extraction, MinIO temp staging
- engine_task.py / engine_save.py: the ot-engine job (local GPU transcription + speakers) and its save
- cpu_task.py: lightweight CPU Whisper; core.py: cloud ASR + DB save
- postprocess.py: CPU task — speaker embeddings, finalize, enrichment hand-off
- enrich.py: background fan-out — search indexing, redaction, speaker attributes/clustering
- dispatch.py: Chain orchestration and batch dispatch
- pipeline_error.py: link_error safety net for failed chains

Shared utilities:
- audio_processor.py: Audio file processing and conversion
- metadata_extractor.py: Media metadata extraction utilities
- speaker_processor.py: Speaker diarization and management
- storage.py: Database storage utilities
- notifications.py: WebSocket notification utilities
"""

from .dispatch import dispatch_batch_transcription
from .dispatch import dispatch_transcription_pipeline

__all__ = [
    "dispatch_transcription_pipeline",
    "dispatch_batch_transcription",
]
