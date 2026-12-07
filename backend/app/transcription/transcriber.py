"""CPU Whisper transcription with faster-whisper's BatchedInferencePipeline.

The lightweight CPU task's decoder (int8 on CPU): ``BatchedInferencePipeline.transcribe()``
with ``word_timestamps=True`` gives batched speed with word-level timestamps. GPU
transcription runs in ``ot-engine``, not here.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterable
from typing import TYPE_CHECKING
from typing import Any

import numpy as np

from app.core import stage_timing
from app.core.pipeline_constants import MAX_WORD_DURATION
from app.transcription.config import TranscriptionConfig

if TYPE_CHECKING:
    from faster_whisper.transcribe import Segment

logger = logging.getLogger(__name__)

# Words below this probability have unreliable cross-attention DTW timestamps
_LOW_CONFIDENCE_THRESHOLD = 0.3


def _validate_word_timestamps(words: list[dict], seg_start: float, seg_end: float) -> None:
    """Enforce monotonicity and plausible durations for word timestamps in-place.

    Cross-attention DTW can produce overlapping or implausibly long word
    timestamps. This pass ensures:
    1. Each word starts at or after the previous word ends (monotonicity)
    2. No single word spans more than MAX_WORD_DURATION seconds
    3. All words remain within [seg_start, seg_end]
    """
    for i, word in enumerate(words):
        # Cap implausible durations first
        if word["end"] - word["start"] > MAX_WORD_DURATION:
            word["end"] = min(word["start"] + MAX_WORD_DURATION, seg_end)

        # Enforce monotonicity: word N starts at or after word N-1 ends
        if i > 0 and word["start"] < words[i - 1]["end"]:
            word["start"] = words[i - 1]["end"]
            # Re-check minimum duration after shift
            if word["end"] <= word["start"]:
                word["end"] = min(word["start"] + 0.01, seg_end)


def _is_crisperwhisper_model(model_name: str) -> bool:
    """Return True if the configured model resolves to a CrisperWhisper build.

    CrisperWhisper needs a verbatim-tokenizer normalization pass (see
    ``app.transcription.crisperwhisper_normalize``) that no other model requires.
    The check resolves the loadable repo id first so admin/env/DB short names
    (``crisperwhisper``), the PyTorch repo id, and the CT2 repo id all match, then
    falls back to a substring match on the raw name for robustness.

    Args:
        model_name: The configured/admin-set model name (short name or repo id).

    Returns:
        Whether the active model is a CrisperWhisper variant.
    """
    if not model_name:
        return False
    try:
        from app.services.asr.model_discovery import resolve_loadable_model_name

        resolved = resolve_loadable_model_name(model_name)
    except ImportError:  # faster_whisper-free context: fall back to raw name substring match
        resolved = model_name
    return "crisper" in resolved.lower() or "crisper" in model_name.lower()


def _resolve_task_and_language(
    model_name: str, source_language: str, translate_to_english: bool
) -> tuple[str, str | None]:
    """Resolve the faster-whisper ``task`` and ``language`` for a model's capabilities.

    Enforces the model's language capability as the final safety net, mirroring the
    capability-aware guards the frontend applies in the settings UI:

    * Translation is only requested when the model advertises ``supports_translation``;
      otherwise it falls back to ``transcribe`` (e.g. large-v3-turbo, CrisperWhisper).
    * For ``english_only`` models (CrisperWhisper, ``.en`` variants) a non-English source
      language is overridden to ``"en"`` so the model is never asked to decode a language
      it does not support. ``"auto"`` is left as auto-detect (``None``).

    Args:
        model_name: The loadable model name/repo id (used for catalog capability lookup).
        source_language: Configured source language ("auto" or an ISO code).
        translate_to_english: Whether the user requested translation to English.

    Returns:
        ``(task, language)`` where task is "translate" or "transcribe" and language is an
        ISO code or ``None`` for auto-detect.
    """
    from app.services.asr.factory import ASRProviderFactory

    caps = ASRProviderFactory.get_model_capabilities("local", model_name)

    if translate_to_english and caps["supports_translation"]:
        task = "translate"
    else:
        if translate_to_english:
            logger.warning(
                "Model %s does not support translation — falling back to transcribe",
                model_name,
            )
        task = "transcribe"

    language = source_language if source_language != "auto" else None

    if caps.get("language_support") == "english_only" and source_language not in ("auto", "en"):
        logger.warning(
            "Model %s is English-only — forcing language to 'en' (requested '%s' is not supported)",
            model_name,
            source_language,
        )
        language = "en"

    return task, language


def _interpolate_low_confidence_words(words: list[dict], seg_start: float, seg_end: float) -> None:
    """Interpolate timestamps for low-probability words from reliable neighbors.

    Words with probability below _LOW_CONFIDENCE_THRESHOLD have unreliable
    cross-attention DTW timestamps. Instead of trusting them, we interpolate
    from the nearest high-confidence neighbors, distributing time evenly
    across the low-confidence span.
    """
    if not words:
        return

    n = len(words)
    # Find runs of consecutive low-confidence words
    i = 0
    while i < n:
        if words[i]["probability"] >= _LOW_CONFIDENCE_THRESHOLD:
            i += 1
            continue

        # Found start of a low-confidence run
        run_start = i
        while i < n and words[i]["probability"] < _LOW_CONFIDENCE_THRESHOLD:
            i += 1
        run_end = i  # exclusive

        # Determine anchor timestamps from reliable neighbors
        left_time = words[run_start - 1]["end"] if run_start > 0 else seg_start
        right_time = words[run_end]["start"] if run_end < n else seg_end

        # Distribute time evenly across the low-confidence run
        run_len = run_end - run_start
        if right_time <= left_time:
            continue  # No room to interpolate
        step = (right_time - left_time) / run_len
        for j in range(run_start, run_end):
            offset = j - run_start
            words[j]["start"] = left_time + offset * step
            words[j]["end"] = left_time + (offset + 1) * step


def _collect_segments(
    segments_gen: Iterable[Segment], audio_duration: float
) -> tuple[list[dict], int]:
    """Consume faster-whisper's segment generator (this is where decoding runs).

    Converts each segment to a dict with validated word timestamps. ``audio_duration`` is
    in seconds (16 kHz samples / 16000).
    """
    segments: list[dict] = []
    total_words = 0
    # Cooperative stand-down checkpoint (issues #809 + #823), resolved ONCE rather than
    # per iteration — this is the decode hot loop. Imported here rather than at module
    # scope because transcriber.py is imported by CPU-only workers too, and this
    # keeps the shutdown machinery off their import path.
    from app.core.task_cancellation import stand_down_if_requested

    for seg in segments_gen:
        # The only unbounded loop in the hot path, so checking here bounds stand-down
        # latency to a single decode batch rather than to the whole file. This is also
        # the ONLY checkpoint the CPU leg reaches once it is under way
        # (transcribe_cpu_task's stage has no other loop), so #823's cancel depends on it
        # for that leg.
        #
        # The per-task cancel half polls Redis at most once every
        # CANCEL_POLL_INTERVAL_S, not once per segment — see that constant's rationale.
        stand_down_if_requested("transcriber.transcribe segment loop")

        seg_start = max(float(seg.start), 0.0)
        seg_end = min(float(seg.end), audio_duration)
        if seg_end <= seg_start:
            continue  # Skip invalid segments

        words = []
        if seg.words:
            for w in seg.words:
                word_start = max(float(w.start), seg_start)
                word_end = min(float(w.end), seg_end)
                if word_end <= word_start:
                    word_end = min(word_start + 0.01, seg_end)
                words.append(
                    {
                        "word": w.word,
                        "start": word_start,
                        "end": word_end,
                        "probability": float(w.probability),
                    }
                )

            # Timestamp sanity: enforce monotonicity and cap implausible durations
            _validate_word_timestamps(words, seg_start, seg_end)

            # Interpolate timestamps for low-confidence words (probability < 0.3)
            # whose cross-attention DTW timestamps are unreliable
            _interpolate_low_confidence_words(words, seg_start, seg_end)

            total_words += len(words)

        segments.append(
            {
                "text": seg.text.strip(),
                "start": seg_start,
                "end": seg_end,
                "words": words,
            }
        )

    return segments, total_words


class Transcriber:
    """Faster-whisper BatchedInferencePipeline with native word timestamps."""

    def __init__(self, config: TranscriptionConfig):
        self.config = config
        # Typed Optional[Any] rather than left to inference. faster_whisper is imported
        # lazily inside load_model() (lite ships no faster-whisper), so the concrete types are
        # not available at module scope — but WITHOUT an annotation mypy infers `None` from
        # this assignment alone and then rejects every later assignment of a real
        # pipeline, including in tests that build a stub. `is_loaded` reads `_pipeline`,
        # so Optional is also the honest description: an unloaded Transcriber is a real,
        # reachable state.
        self._model: Any | None = None
        self._pipeline: Any | None = None

    @property
    def is_loaded(self) -> bool:
        return self._pipeline is not None

    def load_model(self) -> None:
        """Load the WhisperModel and wrap it in BatchedInferencePipeline."""
        from faster_whisper import BatchedInferencePipeline
        from faster_whisper import WhisperModel

        from app.services.asr.model_discovery import resolve_loadable_model_name

        step_start = time.perf_counter()

        # Map any short name / non-CT2 repo id to a CTranslate2 model id that WhisperModel
        # can load. This must happen at the load point (not only in _resolve_model_name) so
        # EVERY path resolves: admin/env/DB defaults AND an explicit model_name override or
        # a per-file reprocess (whisper_model). E.g. "crisperwhisper" or the PyTorch repo
        # "nyrahealth/CrisperWhisper" → "nyrahealth/faster_CrisperWhisper".
        model_id = resolve_loadable_model_name(self.config.model_name)

        logger.info(
            f"Loading faster-whisper model: {model_id} (requested: {self.config.model_name}), "
            f"device={self.config.device}, compute_type={self.config.compute_type}"
        )

        self._model = WhisperModel(
            model_id, device=self.config.device, compute_type=self.config.compute_type
        )
        self._pipeline = BatchedInferencePipeline(model=self._model)

        elapsed = time.perf_counter() - step_start
        logger.info(f"TIMING: transcriber model loaded in {elapsed:.3f}s")

    def transcribe(self, audio: np.ndarray, options: TranscriptionConfig | None = None) -> dict:
        """Batched transcription with word-level timestamps.

        The decode options come from ``options``, the config of the task being processed:
        language, translate, beam and batch size, VAD, accuracy settings and the custom
        vocabulary. A worker shares one cached transcriber across tasks and threads, and
        ``self.config`` is only the config its weights were loaded with, so a caller that
        decodes a task must pass that task's config (issue #1117). Without ``options`` the
        load config is used, which is right only for a transcriber built for one job.

        Args:
            audio: Audio waveform as 16kHz mono float32 numpy array.
            options: The task's config. Defaults to the load config.

        Returns:
            Dict with keys:
                "segments": list of segment dicts, each with
                    "text", "start", "end", "words" (list of word dicts)
                "language": detected language code (str)
        """
        if not self.is_loaded:
            raise RuntimeError("Transcriber model not loaded. Call load_model() first.")

        opts = options if options is not None else self.config
        return self._transcribe_once(audio, opts.batch_size, opts)

    def _transcribe_once(
        self, audio: np.ndarray, batch_size: int, opts: TranscriptionConfig
    ) -> dict:
        step_start = time.perf_counter()

        # Capabilities are those of the LOADED model, so the model name comes from the load
        # config; the language and translate request come from this task.
        task, language = _resolve_task_and_language(
            self.config.model_name,
            opts.source_language,
            opts.translate_to_english,
        )
        terms = [t.strip() for t in (opts.vocabulary or ()) if t and t.strip()]
        hotwords = ", ".join(terms) if terms else None

        logger.info(
            f"Transcribing: task={task}, language={language or 'auto'}, "
            f"batch_size={batch_size}, beam_size={opts.beam_size}, "
            f"vocabulary_terms={len(terms)}"
        )

        assert self._pipeline is not None, "Pipeline not initialized"
        kwargs: dict = dict(
            batch_size=batch_size,
            word_timestamps=True,
            beam_size=opts.beam_size,
            task=task,
            language=language,
            vad_filter=True,
            vad_parameters={
                "threshold": opts.vad_threshold,
                "min_silence_duration_ms": opts.vad_min_silence_ms,
                "min_speech_duration_ms": opts.vad_min_speech_ms,
                "speech_pad_ms": opts.vad_speech_pad_ms,
            },
            repetition_penalty=opts.repetition_penalty,
            # faster-whisper puts these in the decoder prompt (truncated to half the context);
            # it is ignored when a prefix is set, and none is.
            hotwords=hotwords,
        )
        if opts.hallucination_silence_threshold is not None:
            kwargs["hallucination_silence_threshold"] = opts.hallucination_silence_threshold

        # faster-whisper's batched pipeline runs VAD and feature extraction here, before it
        # returns; decoding happens as the generator below is consumed (#1134 stages).
        with stage_timing.stage("vad"):
            segments_gen, info = self._pipeline.transcribe(audio, **kwargs)

        with stage_timing.stage("asr"):
            segments, total_words = _collect_segments(segments_gen, len(audio) / 16000)

        # CrisperWhisper's verbatim tokenizer emits comma-prefixed, punctuation-glued
        # word tokens with no internal spacing. Reshape them into the standard
        # leading-space whisper convention so downstream text rebuild, word counting,
        # garbage detection, diarization assignment and the issue-#193 boundary smoother
        # all work. Gated to CrisperWhisper only — turbo/large-v3 are untouched.
        if _is_crisperwhisper_model(self.config.model_name):
            from app.transcription.crisperwhisper_normalize import normalize_crisperwhisper

            segments = normalize_crisperwhisper(segments)
            total_words = sum(len(s["words"]) for s in segments)
            logger.info("Applied CrisperWhisper normalization to %d segments", len(segments))

        elapsed = time.perf_counter() - step_start
        logger.info(
            f"TIMING: transcription completed in {elapsed:.3f}s - "
            f"{len(segments)} segments, {total_words} words with timestamps, "
            f"language={info.language}"
        )

        return {"segments": segments, "language": info.language}

    def unload_model(self) -> None:
        """Release the model (CTranslate2 frees it when the last reference goes)."""
        self._pipeline = None
        self._model = None
        logger.info("Transcriber model unloaded")


_cached: tuple[str, Transcriber] | None = None
_cache_lock = threading.Lock()


def get_transcriber(config: TranscriptionConfig) -> Transcriber:
    """The worker's loaded transcriber for ``config``'s model, loaded once and reused.

    A config with another model, compute type or device (``config_hash``) releases the old
    model and loads the new one. Decode options are per call (``transcribe(options=)``), so
    tasks sharing the model never share a task's settings.
    """
    global _cached
    key = config.config_hash()
    with _cache_lock:
        if _cached is not None and _cached[0] == key:
            return _cached[1]
        if _cached is not None:
            logger.info("Transcriber config changed, releasing the old model")
            _cached[1].unload_model()
        transcriber = Transcriber(config)
        transcriber.load_model()
        _cached = (key, transcriber)
        return transcriber
