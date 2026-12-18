"""Local ASR provider — wraps the existing TranscriptionPipeline (zero changes)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from .base import ASRProvider
from .types import ASRConfig
from .types import ASRResult

logger = logging.getLogger(__name__)


class LocalASRProvider(ASRProvider):
    """This server's transcription: ``ot-engine`` (GPU) or a lightweight CPU Whisper model.

    The work runs in the engine job (``tasks/transcription/engine_task.py``) or the CPU task;
    this class exists for interface completeness and connection testing.
    """

    @property
    def provider_name(self) -> str:
        """Return the provider's identifier."""
        return "local"

    def supports_diarization(self) -> bool:
        """Return whether this provider can label speakers."""
        return True

    def supports_translation(self) -> bool:
        """Return whether this provider can translate to English."""
        return True

    def validate_connection(self) -> tuple[bool, str, float]:
        """Ask the engine for its capacity."""
        from app.engine_client.client import get_client
        from app.engine_client.errors import EngineError

        start = time.monotonic()
        try:
            get_client().capacity()
        except (EngineError, OSError) as exc:
            return False, f"engine unreachable ({type(exc).__name__})", 0.0
        return True, "engine reachable", (time.monotonic() - start) * 1000

    def transcribe(
        self,
        audio_path: str,
        config: ASRConfig,
        progress_callback: Callable[[float, str], None] | None = None,
    ) -> ASRResult:
        """Not called directly: the engine job and the CPU task transcribe local runs."""
        raise NotImplementedError(
            "LocalASRProvider.transcribe() is not called directly. "
            "The engine job and the CPU task transcribe local runs."
        )
