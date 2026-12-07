"""Phase D.2 — model-lifecycle + VRAM-policy integration tests.

Asserts three invariants:

1. Transcriber load -> transcribe -> unload -> diarizer load -> run completes
   without error using the production ModelManager.
2. Handoff residue (NVML delta from pre-load baseline to post-
   release_transcriber) is within _CUDA_CONTEXT_MB + 50 MB tolerance.
   Measured floor is 300 MB on (torch 2.8.0+cu128, driver 580.126, A6000);
   tolerance = 350 MB. Any regression above this means new unreleased
   state was introduced in Transcriber.unload_model or its callees.
3. SpeakerDiarizer's embedding batch size is pinned at EMBEDDING_BATCH_SIZE = 16
   (superseding the earlier DIARIZATION_VRAM_BUDGET_MB budget-aware auto-scaler,
   removed in 7ed7456e once Phase-A measurement showed bs=16 matches larger
   batches on throughput/DER at a fraction of the VRAM — see
   docs/diarization-vram-profile/README.md). PYANNOTE_FORCE_EMBEDDING_BATCH_SIZE
   is set to match, so pyannote's own batching agrees with ours.

Run (in-container — the prod image has no pytest, so this needs the test image;
issue #577):

    ./scripts/run-diarization-gpu-tests.sh \\
        tests/integration/test_diarizer_lifecycle.py -v -o addopts= -m gpu

`-o addopts= -m gpu` is not optional: pyproject's default selector is
``-m 'not integration and not gpu'``, which deselects every test in this module and
exits 0. Running the whole GPU diarization set (this module plus the perf gates and
the RTTM regression) is just ``./scripts/run-diarization-gpu-tests.sh`` with no args.

Refs: plan i-need-a-full-stateful-origami.md D.2.
"""

from __future__ import annotations

import os
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from tests import gpu_memory

pytestmark = pytest.mark.gpu

BENCHMARK_ROOT = Path("/app/benchmark/test_audio")

# Phase A.6b measured floor + 50 MB tolerance for future jitter.
RESIDUE_GATE_MB = 350


def _in_container() -> bool:
    return Path("/.dockerenv").exists() or os.environ.get("OPENTRANSCRIBE_IN_CONTAINER") == "1"


@pytest.fixture(scope="module")
def ensure_container() -> None:
    if not _in_container():
        pytest.skip("Lifecycle tests require the benchmark container (see D.2 docstring)")


@pytest.fixture(scope="module")
def torch_cuda() -> object:
    """torch + an available CUDA device, else skip.

    ``importorskip`` rather than ``try/except ImportError: pytest.skip`` — same outcome for a
    genuinely absent torch (CPU-only worker), but it cannot swallow an ImportError raised from
    *inside* torch's own import, which would be a real failure reported as a skip (issue #431).
    """
    torch = pytest.importorskip("torch", reason="torch not installed (CPU-only environment)")
    if not torch.cuda.is_available():
        pytest.skip("CUDA not available")
    return torch


def _load_audio(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        if wf.getframerate() != 16000:
            raise AssertionError("expected 16kHz audio")
        return (
            np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32)
            / 32768.0
        )


def _read_settled(
    co_tenants: frozenset[int], timeout_s: float = 10.0, tolerance_mb: float = 1.0
) -> gpu_memory.GpuMemory:
    """Poll NVML until two consecutive readings of our own usage agree.

    Replaces a fixed sleep: the driver releases freed pages asynchronously, so the reading
    is only a measurement once it stops moving. Raises if it never does.
    """
    deadline = time.monotonic() + timeout_s
    previous = gpu_memory.read()
    while time.monotonic() < deadline:
        current = gpu_memory.read()
        if (
            abs(
                gpu_memory.usage_excluding(current, co_tenants)
                - gpu_memory.usage_excluding(previous, co_tenants)
            )
            <= tolerance_mb
        ):
            return current
        previous = current
        time.sleep(0.1)
    raise AssertionError(f"NVML reading did not settle within {timeout_s}s")


def test_handoff_residue_within_gate(
    ensure_container: None,
    torch_cuda: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transcriber -> release must not leave > RESIDUE_GATE_MB above baseline."""
    import gc

    import torch

    from app.transcription.config import TranscriptionConfig
    from app.transcription.transcriber import Transcriber

    wav_path = BENCHMARK_ROOT / "0.5h_1899s.wav"
    if not wav_path.exists():
        pytest.skip(f"benchmark audio missing: {wav_path}")
    audio = _load_audio(wav_path)

    # Captured BEFORE anything in this process touches CUDA, so every PID in it belongs to
    # someone else. Subtracting them is what makes this a measurement of *our* process
    # rather than of the whole card — see tests/gpu_memory.py for the run where a
    # co-tenant's 5.2 GB model load was reported here as a 5363 MB handoff regression.
    co_tenants = gpu_memory.co_tenant_pids()
    before = gpu_memory.read()
    baseline = gpu_memory.usage_excluding(before, co_tenants)

    cfg = TranscriptionConfig(
        model_name="base",
        compute_type="float16",
        device="cuda",
        device_index=0,
        beam_size=1,
        batch_size=8,
        enable_diarization=False,
    )
    t = Transcriber(cfg)
    t.load_model()
    t.transcribe(audio)
    t.unload_model()
    del t
    gc.collect()
    torch.cuda.empty_cache()
    torch.cuda.synchronize()
    after = _read_settled(co_tenants)
    # Raises rather than reporting ~0 if the baseline was taken too late to be a baseline.
    gpu_memory.assert_self_is_measured(after, co_tenants)
    post_release = gpu_memory.usage_excluding(after, co_tenants)
    residue = post_release - baseline

    assert residue <= RESIDUE_GATE_MB, (
        f"Handoff residue regression: {residue:.1f} MB above baseline "
        f"(gate: {RESIDUE_GATE_MB} MB). baseline={baseline:.1f} "
        f"post_release={post_release:.1f}. Phase A.6b floor was 278 MB; a "
        f"jump suggests new unreleased state in Transcriber.unload_model.\n"
        f"  before: {gpu_memory.describe(before, co_tenants)}\n"
        f"  after:  {gpu_memory.describe(after, co_tenants)}\n"
        f"A co-tenant PID present in 'after' but absent from 'before' started mid-test and "
        f"is counted against us — re-run on a quieter card before believing this number."
    )


def test_embedding_batch_is_pinned_at_16(
    ensure_container: None,
    torch_cuda: object,
) -> None:
    """Loaded diarizer must pin embedding_batch_size = 16 regardless of VRAM.

    The Phase A finding is that bs=16 saturates throughput; any future code
    change that auto-scales above 16 or falls below 16 on "tight" GPUs is a
    regression we want to catch here.
    """
    from app.transcription.config import TranscriptionConfig
    from app.transcription.diarizer import SpeakerDiarizer

    assert SpeakerDiarizer.EMBEDDING_BATCH_SIZE == 16, (
        "The Phase A pinned value changed. Before touching it, re-run "
        "scripts/vram-probe-diarization.py --small-batch-sweep and update "
        "docs/diarization-vram-profile/README.md."
    )

    cfg = TranscriptionConfig(
        model_name="base",
        compute_type="float16",
        device="cuda",
        device_index=0,
        hf_token=os.environ.get("HUGGINGFACE_TOKEN"),
    )
    diarizer = SpeakerDiarizer(cfg)
    diarizer.load_model()
    assert diarizer._pipeline is not None
    assert diarizer._pipeline.embedding_batch_size == 16
    assert os.environ.get("PYANNOTE_FORCE_EMBEDDING_BATCH_SIZE") == "16"
    diarizer.unload_model()


def test_model_manager_sequential_handoff(
    ensure_container: None,
    torch_cuda: object,
) -> None:
    """ModelManager.release_transcriber + get_diarizer completes."""
    import torch

    from app.transcription.config import TranscriptionConfig
    from app.transcription.model_manager import ModelManager

    cfg = TranscriptionConfig(
        model_name="base",
        compute_type="float16",
        device="cuda",
        device_index=0,
        beam_size=1,
        batch_size=8,
        hf_token=os.environ.get("HUGGINGFACE_TOKEN"),
    )
    mm = ModelManager.get_instance()
    mm.release_all()  # clean slate

    transcriber = mm.get_transcriber(cfg)
    assert transcriber.is_loaded is True
    mm.release_transcriber()
    assert transcriber.is_loaded is False, "release_transcriber left the model resident"
    torch.cuda.empty_cache()

    diarizer = mm.get_diarizer(cfg)
    assert diarizer.is_loaded is True
    assert transcriber.is_loaded is False, "loading the diarizer reloaded the transcriber"
    mm.release_all()
    assert diarizer.is_loaded is False, "release_all left the diarizer resident"
    torch.cuda.empty_cache()
