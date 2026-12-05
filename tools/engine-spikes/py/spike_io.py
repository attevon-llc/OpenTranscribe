"""Shared helpers of the Python spike scripts: the ot-spike-result/v1 envelope, the GPU-0 guard
and the corpus-manifest loader. Mirrors `spike-asr-common` (Rust) so both sides write the same
shapes."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

SCHEMA = 'ot-spike-result/v1'
HYP_SCHEMA = 'ot-parity-hyp/v1'


class GuardError(RuntimeError):
    """The GPU-0 guard refused to start."""


def forbidden_gpus(raw: str | None = None) -> set[int]:
    """Physical GPU indices a spike must never use (`OT_FORBIDDEN_GPUS`, default `0`)."""
    value = os.environ.get('OT_FORBIDDEN_GPUS', '0') if raw is None else raw
    try:
        return {int(x) for x in value.split(',') if x.strip()}
    except ValueError as exc:
        raise GuardError(f'cannot parse OT_FORBIDDEN_GPUS={value!r}') from exc


def guard_gpu(
    visible: str | None = None,
    forbidden: set[int] | None = None,
    order: str | None = None,
) -> int:
    """Return the physical index of the first visible GPU, or raise `GuardError`.

    Refuses a `CUDA_DEVICE_ORDER` other than `PCI_BUS_ID`, an unset `CUDA_VISIBLE_DEVICES` (the process would see GPU 0) and any listed
    index that is forbidden. UUID entries cannot be resolved without NVML and are refused.
    """
    order_value = os.environ.get('CUDA_DEVICE_ORDER') if order is None else order
    if order_value != 'PCI_BUS_ID':
        raise GuardError(
            f'CUDA_DEVICE_ORDER must be PCI_BUS_ID (got {order_value!r}); set '
            'CUDA_DEVICE_ORDER=PCI_BUS_ID because CUDA defaults to fastest-first, so '
            'CUDA_VISIBLE_DEVICES indices otherwise do not match nvidia-smi'
        )
    value = os.environ.get('CUDA_VISIBLE_DEVICES', '') if visible is None else visible
    entries = [e.strip() for e in value.split(',') if e.strip()]
    if not entries:
        raise GuardError(
            'CUDA_VISIBLE_DEVICES is not set; run with e.g. CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1'
        )
    blocked = forbidden_gpus() if forbidden is None else forbidden
    indices: list[int] = []
    for entry in entries:
        if not entry.isdigit():
            raise GuardError(f'use numeric CUDA_VISIBLE_DEVICES entries, got {entry!r}')
        indices.append(int(entry))
    for index in indices:
        if index in blocked:
            raise GuardError(f'physical GPU {index} is forbidden; this spike never targets it')
    return indices[0]


def load_manifest(path: Path, audio_dir: Path) -> list[tuple[str, Path]]:
    """`(recording_id, wav_path)` pairs from a `parity_*.json` manifest."""
    files = json.loads(path.read_text())['files']
    out = []
    for entry in files:
        name = entry['filename']
        stem = Path(name).name.split('.')[0]
        out.append((entry.get('recording_id') or stem, audio_dir / name))
    return out


def write_result(
    path: Path,
    spike: str,
    script: str,
    args: dict[str, Any],
    metrics: dict[str, Any],
    pins: dict[str, str] | None = None,
    notes: list[str] | None = None,
) -> None:
    """Write one `ot-spike-result/v1` JSON, creating parent directories."""
    envelope = {
        'schema': SCHEMA,
        'spike': spike,
        'bin': script,
        'unix_time': int(time.time()),
        'cuda_visible_devices': os.environ.get('CUDA_VISIBLE_DEVICES'),
        'cuda_device_order': os.environ.get('CUDA_DEVICE_ORDER'),
        'pins': pins or {},
        'args': args,
        'vram': None,
        'metrics': metrics,
        'notes': notes or [],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(envelope, indent=2, sort_keys=True) + '\n')


def write_hyp(
    out_dir: Path,
    recording_id: str,
    system: str,
    system_meta: dict[str, Any],
    audio_sha256: str,
    duration_s: float,
    words: list[dict[str, Any]],
) -> Path:
    """Write `<out_dir>/<system>/<recording_id>.json` as `ot-parity-hyp/v1` (ASR only)."""
    target = out_dir / system
    target.mkdir(parents=True, exist_ok=True)
    doc = {
        'schema': HYP_SCHEMA,
        'recording_id': recording_id,
        'system': system,
        'system_meta': system_meta,
        'audio_sha256': audio_sha256,
        'duration_s': duration_s,
        'words': words,
        'turns': [],
    }
    path = target / f'{recording_id}.json'
    path.write_text(json.dumps(doc, indent=2) + '\n')
    return path
