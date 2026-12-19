#!/usr/bin/env python3
"""Regenerate the pickle fixtures of ``ot-engine models convert`` (engine/crates/ot-engine-server/tests/fixtures/pickle).

    python -I scripts/bench/model_parity/make_pickle_fixtures.py [--check]

``tiny.bin`` is a ``torch.save`` checkpoint (zip with ``data.pkl``) of a small flat state dict:
float32 matrices and vectors, a float16 and an int64 tensor, a pair of tensors sharing one storage
and a slice with a storage offset, the layouts a real checkpoint has. ``tiny.safetensors`` is what
the oracle, ``convert_for_mirror.pickle_to_safetensors`` (torch ``weights_only`` load, then
``safetensors.torch.save_file``), writes from it: the Rust conversion must reproduce those bytes
exactly. ``hostile.bin`` is a zip whose ``data.pkl`` would call ``os.mkdir`` if anyone unpickled
it; the Rust test proves the reader never runs it. ``nemo_tiny.ckpt`` is the weights member of a
NeMo checkpoint in miniature (``models::nemo`` keeps the runtime's prefixes, drops batch counters
and casts to float32). Output is deterministic (seeded), and
``--check`` fails when the committed files differ. Needs torch and safetensors (the venv of
``backend/``), imported where used.
"""

from __future__ import annotations

import argparse
import os
import pickle
import sys
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from convert_for_mirror import pickle_to_safetensors
from parity_common import REPO

TARGET = REPO / 'engine' / 'crates' / 'ot-engine-server' / 'tests' / 'fixtures' / 'pickle'
#: Created by ``hostile.bin`` if its pickle is ever executed; the Rust test asserts it is absent.
PAYLOAD_PATH = str(Path(tempfile.gettempdir()) / 'ot-engine-pickle-must-never-run')


class _Hostile:
    """Unpickling this calls ``os.mkdir(PAYLOAD_PATH)``."""

    def __reduce__(self) -> tuple[Callable[[str], None], tuple[str]]:
        return (os.mkdir, (PAYLOAD_PATH,))


def build_tiny(path: Path) -> None:
    """Write the ``tiny.bin`` checkpoint."""
    import torch

    generator = torch.Generator().manual_seed(7)
    base = torch.randn(6, 4, generator=generator)
    state = {
        'encoder.layer.0.weight': torch.randn(8, 5, generator=generator),
        'encoder.layer.0.bias': torch.randn(8, generator=generator),
        'encoder.embed.weight': base,
        'encoder.embed.alias': base,
        'encoder.embed.tail': base[2:5],
        'head.scale': torch.randn(3, generator=generator).half(),
        'head.position_ids': torch.arange(9, dtype=torch.int64).reshape(1, 9),
    }
    torch.save(state, path)


def build_nemo(path: Path) -> None:
    """Write ``nemo_tiny.ckpt``: a NeMo-named state dict for a three-token RNNT."""
    import torch

    generator = torch.Generator().manual_seed(11)
    state = {
        'preprocessor.featurizer.fb': torch.randn(1, 2, 3, generator=generator),
        'encoder.layers.0.norm.weight': torch.randn(4, generator=generator),
        'encoder.layers.0.scale': torch.randn(2, generator=generator).half(),
        'encoder.pre_encode.bn.num_batches_tracked': torch.tensor(5, dtype=torch.int64),
        'decoder.prediction.embed.weight': torch.randn(4, 2, generator=generator),
        'joint.joint_net.2.weight': torch.randn(4, 2, generator=generator),
        'ctc_decoder.decoder_layers.0.weight': torch.randn(2, 2, generator=generator),
    }
    torch.save(state, path)


def build_hostile(path: Path) -> None:
    """Write ``hostile.bin``: a torch-shaped zip whose pickle executes if it is ever loaded."""
    payload = pickle.dumps(_Hostile(), protocol=2)
    with zipfile.ZipFile(path, 'w') as archive:
        for name, body in (('hostile/data.pkl', payload), ('hostile/version', b'3\n')):
            # A fixed timestamp keeps the file reproducible.
            archive.writestr(zipfile.ZipInfo(name, date_time=(2026, 12, 6, 0, 0, 0)), body)


def build_all(out: Path) -> dict[str, bytes]:
    """The four fixtures written under ``out``, as name to bytes."""
    out.mkdir(parents=True, exist_ok=True)
    build_tiny(out / 'tiny.bin')
    pickle_to_safetensors(out / 'tiny.bin', out / 'tiny.safetensors')
    build_hostile(out / 'hostile.bin')
    build_nemo(out / 'nemo_tiny.ckpt')
    return {p.name: p.read_bytes() for p in sorted(out.iterdir())}


def main() -> int:
    """Write the fixtures, or with ``--check`` compare a fresh build to the committed ones."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--check', action='store_true', help='fail when the committed files differ')
    args = parser.parse_args()
    if not args.check:
        build_all(TARGET)
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        fresh = build_all(Path(tmp))
    committed = {p.name: p.read_bytes() for p in sorted(TARGET.iterdir())}
    if fresh != committed:
        print('pickle fixtures differ from a fresh build; rerun without --check', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
