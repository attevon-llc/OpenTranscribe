"""Shared helpers of the native-Whisper oracle scripts (WN plan section 3.1).

Standard library only, so every oracle script's ``--help`` and the unit tests run without torch.
The synthetic model's token layout lives here once: the generator, both oracles and the Rust
fixtures loader agree on it through the numbers this module computes.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

# Isolated mode (python -I) drops the script directory, so put scripts/ on the path for the shared reader.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bench_parallel.gpu_policy import forbidden_gpus_from_env

if TYPE_CHECKING:
    import numpy as np

# The synthetic model is the real layout shrunk: text ids, then `<|endoftext|>`, `<|startoftranscript|>`,
# the languages, the two tasks, the three markers, `<|notimestamps|>` and 1,501 timestamp tokens.
SYNTH_VOCAB = 2048
SYNTH_LANGUAGES = ('en', 'de', 'fr', 'es')
SYNTH_N_MELS = 80
SYNTH_FRAMES = 3000
TIMESTAMP_TOKENS = 1501  # <|0.00|> .. <|30.00|>, 20 ms apart


def synth_layout() -> dict[str, Any]:
    """Token ids of the synthetic vocabulary, derived from the layout above."""
    timestamp_begin = SYNTH_VOCAB - TIMESTAMP_TOKENS
    no_timestamps = timestamp_begin - 1
    specials = [
        '<|endoftext|>',
        '<|startoftranscript|>',
        *(f'<|{lang}|>' for lang in SYNTH_LANGUAGES),
        '<|translate|>',
        '<|transcribe|>',
        '<|startoflm|>',
        '<|startofprev|>',
        '<|nocaptions|>',
        '<|notimestamps|>',
    ]
    first_special = no_timestamps + 1 - len(specials)
    ids = {name: first_special + i for i, name in enumerate(specials)}
    return {
        'text_vocab': first_special,
        'timestamp_begin': timestamp_begin,
        'no_timestamps': no_timestamps,
        'special_tokens': specials,
        'ids': ids,
        'eot': ids['<|endoftext|>'],
        'sot': ids['<|startoftranscript|>'],
        'languages': {lang: ids[f'<|{lang}|>'] for lang in SYNTH_LANGUAGES},
        'translate': ids['<|translate|>'],
        'transcribe': ids['<|transcribe|>'],
        'sot_lm': ids['<|startoflm|>'],
        'sot_prev': ids['<|startofprev|>'],
        'no_speech': ids['<|nocaptions|>'],
    }


def sha256_file(path: Path) -> str:
    """Return the SHA-256 hex digest of the file at ``path``."""
    digest = hashlib.sha256()
    with path.open('rb') as fh:
        for block in iter(lambda: fh.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def write_manifest(directory: Path, name: str = 'MANIFEST.sha256') -> Path:
    """Write ``sha256sum``-format lines for every regular file under ``directory`` but the manifest."""
    lines = [
        f'{sha256_file(p)}  {p.relative_to(directory).as_posix()}'
        for p in sorted(directory.rglob('*'))
        if p.is_file() and p.name != name
    ]
    target = directory / name
    target.write_text('\n'.join(lines) + '\n')
    return target


def dump_json(path: Path, doc: Any) -> None:
    """Canonical JSON (sorted keys, two-space indent, trailing newline) so reruns are byte-equal."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + '\n')


def refuse_forbidden_gpu() -> None:
    """Exit 2 when ``CUDA_VISIBLE_DEVICES`` names a forbidden physical GPU (default: GPU 0).

    Mirrors ``scripts/bench/run_benchmark.py`` ``OT_FORBIDDEN_GPUS`` handling. An unset or empty variable
    is allowed only for CPU runs, which never touch a device; GPU scripts call
    :func:`require_gpu_selection` instead. The indices are nvidia-smi's, which CUDA follows only
    under ``CUDA_DEVICE_ORDER=PCI_BUS_ID``; its default, ``FASTEST_FIRST``, makes ``1`` the A6000 at
    84:00 on the development host, so an index without that order is refused.
    """
    visible = os.environ.get('CUDA_VISIBLE_DEVICES', '')
    forbidden = forbidden_gpus_from_env(os.environ)
    entries = [e.strip() for e in visible.split(',') if e.strip()]
    if entries and os.environ.get('CUDA_DEVICE_ORDER', '').strip() != 'PCI_BUS_ID':
        sys.exit(
            f'refused: CUDA_VISIBLE_DEVICES={visible!r} needs CUDA_DEVICE_ORDER=PCI_BUS_ID '
            '(CUDA defaults to FASTEST_FIRST, which is not the nvidia-smi numbering)'
        )
    for entry in entries:
        if not entry.isdigit() or int(entry) in forbidden:
            sys.exit(
                f'refused: CUDA_VISIBLE_DEVICES={visible!r} names a forbidden or unresolvable GPU'
            )


def require_gpu_selection() -> None:
    """GPU oracles must be pinned to one allowed card by the caller; an unset variable is refused."""
    if not os.environ.get('CUDA_VISIBLE_DEVICES', '').strip():
        sys.exit(
            'refused: set CUDA_VISIBLE_DEVICES to an allowed GPU (never GPU 0) with '
            'CUDA_DEVICE_ORDER=PCI_BUS_ID, e.g. CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1'
        )
    refuse_forbidden_gpu()


CUDA12_REEXEC_ENV = 'OT_WN_CUDA12_REEXEC'


def cuda12_reexec_env(
    environ: Mapping[str, str], lib_dirs: Callable[[], list[str]]
) -> dict[str, str] | None:
    """The environment to re-execute with, or ``None`` when this process already runs under it."""
    if environ.get(CUDA12_REEXEC_ENV):
        return None
    inherited = [d for d in environ.get('LD_LIBRARY_PATH', '').split(os.pathsep) if d]
    env = dict(environ)
    env['LD_LIBRARY_PATH'] = os.pathsep.join([*lib_dirs(), *inherited])
    env[CUDA12_REEXEC_ENV] = '1'
    return env


def _cuda12_lib_dirs() -> list[str]:
    return [
        importlib.import_module(m).__path__[0] for m in ('nvidia.cublas.lib', 'nvidia.cudnn.lib')
    ]


def ensure_cuda12_runtime() -> None:
    """Re-execute once with the pinned CUDA 12 cuBLAS and cuDNN 9 wheels on ``LD_LIBRARY_PATH``.

    CTranslate2 4.8.4 dlopens ``libcublas.so.12`` and cuDNN 9; a CUDA 13 host has neither, and the
    dynamic loader reads ``LD_LIBRARY_PATH`` only at process start. This is the faster-whisper
    README's documented setup (GPU section: ``nvidia-cublas-cu12`` plus ``nvidia-cudnn-cu12==9.*``
    with their ``lib`` directories on ``LD_LIBRARY_PATH``), done by the script instead of the caller.
    """
    env = cuda12_reexec_env(os.environ, _cuda12_lib_dirs)
    if env is not None:
        sys.exit(subprocess.run([sys.executable, *sys.argv], env=env, check=False).returncode)


# Valid mel frames of the eight synthetic inputs: the rest is zero padding, as faster-whisper pads
# features, so the alignment crop and the padded tail are both exercised.
SYNTH_VALID_FRAMES = (3000, 3000, 1800, 2400, 3000, 1000, 2700, 3000)


def synth_features(seed: int = 1234) -> np.ndarray:
    """``[8, 80, 3000]`` float32 features whose values are exactly representable in FP16.

    Smooth positive-and-negative fields (a moving average of Gaussian noise plus a per-mel offset),
    zero after each input's valid frames. FP16-exact so a fixture can store them at half size and
    every consumer reads identical values.
    """
    import numpy as np

    out = np.zeros((len(SYNTH_VALID_FRAMES), SYNTH_N_MELS, SYNTH_FRAMES), dtype=np.float32)
    kernel = np.ones(25) / 25.0
    for i, valid in enumerate(SYNTH_VALID_FRAMES):
        rng = np.random.default_rng(seed * 1000 + i)
        noise = rng.standard_normal((SYNTH_N_MELS, valid + 24))
        smooth = np.stack([np.convolve(row, kernel, mode='valid') for row in noise])
        offset = rng.uniform(-0.5, 0.5, size=(SYNTH_N_MELS, 1))
        out[i, :, :valid] = (2.5 * smooth + offset).astype(np.float16).astype(np.float32)
    return out
