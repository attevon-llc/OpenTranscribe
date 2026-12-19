#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "numpy==2.4.6",
#   "safetensors==0.8.0",
#   "torch==2.11.0",
# ]
# ///
r"""PyTorch CPU oracle of the ``nlstm`` host reference (full-pipeline plan section 3.2, RF-K2).

    CUDA_VISIBLE_DEVICES= HF_HUB_OFFLINE=1 backend/venv/bin/python -I \\
        scripts/bench/encoder_oracle/lstm_refs.py --out engine/crates/ot-nn/tests/fixtures/lstm_refs

GLiNER's ``LstmSeq2SeqEncoder`` (gliner 0.2.30 ``modeling/layers.py``) as it runs:
``nn.LSTM(input, hidden, bidirectional=True, batch_first=True)`` over
``pack_padded_sequence(x, lengths, batch_first=True, enforce_sorted=False)`` and back through
``pad_packed_sequence`` (here with ``total_length`` = the padded steps, so the output keeps the
input's shape). Each case stores the inputs, the lengths and the output in ``refs.safetensors``
with its parameters in ``refs.json`` and a ``MANIFEST.sha256``; ``engine/crates/ot-nn/tests/
kernel_refs/lstm.rs`` checks ``ot_nn::reference::lstm`` against them.

- ``small``: 3 items of lengths 9, 5 and 1, input 24, hidden 20, seeded torch weights stored in
  PyTorch's layout (``weight_ih_l0``, ``weight_hh_l0``, ``bias_ih_l0``, ``bias_hh_l0`` and the
  ``_reverse`` set).
- ``wide``: GLiNER's hidden width (384) at input 32, 2 items of lengths 12 and 7. Its weights
  would be 2.6 MB, so both sides draw them from the same integer hash instead
  (``synthetic`` below, ``ot_nn::reference::lstm::OwnedWeights::synthetic`` in Rust); the
  fixture keeps the first 256 values of every tensor so a drift between the two generators fails
  loudly before any LSTM arithmetic is compared.

Inputs are FP16-representable, as the encoder's FP16 hidden states are. Torch is imported
inside ``main`` so ``--help`` works without it.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np

SEED = 20261206
WIDE_SEED = 2026
PROBE = 256
MASK = 0xFFFFFFFF


def synthetic(n: int, seed: int, bound: float) -> np.ndarray:
    """Mirror ``ot_nn::reference::lstm::synthetic``.

    A 32-bit hash of (index, seed) maps to ``(2u - 1) * bound`` in float64, rounded once to float32.
    """
    import numpy as np

    i = np.arange(n, dtype=np.uint64)
    z = (i * 0x9E3779B1 + ((seed * 0x85EBCA77) & MASK) + 0x165667B1) & MASK
    z ^= z >> np.uint64(15)
    z = (z * 0x2C1B3C6D) & MASK
    z ^= z >> np.uint64(12)
    z = (z * 0x297A2D39) & MASK
    z ^= z >> np.uint64(15)
    u = z.astype(np.float64) / 4294967296.0
    return ((2.0 * u - 1.0) * bound).astype(np.float32)


def synthetic_weights(inp: int, hidden: int, seed: int, direction: int) -> dict:
    """``OwnedWeights::synthetic``: PyTorch-layout parameters of one direction."""
    rows = 4 * hidden
    base = (seed + 16 * direction) & MASK
    return {
        'w_ih': synthetic(rows * inp, base, 1.6 / inp**0.5).reshape(rows, inp),
        'w_hh': synthetic(rows * hidden, (base + 1) & MASK, 2.0 / hidden**0.5).reshape(
            rows, hidden
        ),
        'b_ih': synthetic(rows, (base + 2) & MASK, 0.25),
        'b_hh': synthetic(rows, (base + 3) & MASK, 0.25),
    }


def main() -> int:
    """Write the LSTM reference fixtures into ``--out``."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--out', type=Path, required=True, help='fixture directory to write')
    args = parser.parse_args()

    import torch
    from safetensors.torch import save_file
    from torch.nn.utils.rnn import pack_padded_sequence, pad_packed_sequence

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'wn_oracle'))
    from wn_common import write_manifest

    torch.manual_seed(SEED)
    tensors: dict[str, torch.Tensor] = {}
    cases: dict[str, dict] = {}
    names = ('w_ih', 'w_hh', 'b_ih', 'b_hh')

    def run(case: Any, x: Any, lens: Any, params: Any, store_weights: Any) -> None:
        batch, steps, inp = x.shape
        hidden = params[0]['w_hh'].shape[1]
        lstm = torch.nn.LSTM(inp, hidden, bidirectional=True, batch_first=True)
        with torch.no_grad():
            for direction, suffix in enumerate(('', '_reverse')):
                for name, torch_name in zip(
                    names, ('weight_ih', 'weight_hh', 'bias_ih', 'bias_hh'), strict=True
                ):
                    getattr(lstm, f'{torch_name}_l0{suffix}').copy_(
                        torch.as_tensor(params[direction][name])
                    )
            packed = pack_padded_sequence(
                x, torch.tensor(lens), batch_first=True, enforce_sorted=False
            )
            out, _ = lstm(packed)
            out, _ = pad_packed_sequence(out, batch_first=True, total_length=steps)
        tensors[f'{case}.x'] = x.reshape(batch * steps, inp).contiguous()
        tensors[f'{case}.lens'] = torch.tensor(lens, dtype=torch.int32)
        tensors[f'{case}.out'] = out.reshape(batch * steps, 2 * hidden).contiguous()
        for direction in (0, 1):
            for name in names:
                value = torch.as_tensor(params[direction][name]).contiguous()
                if store_weights:
                    tensors[f'{case}.{name}.{direction}'] = value
                else:
                    tensors[f'{case}.probe.{name}.{direction}'] = value.flatten()[
                        :PROBE
                    ].contiguous()
        cases[case] = {'batch': batch, 'steps': steps, 'input': inp, 'hidden': hidden, 'lens': lens}

    # --- small: seeded torch weights at a scale where every gate is far from saturation ----------
    batch, steps, inp, hidden, lens = 3, 9, 24, 20, [9, 5, 1]
    params = [
        {
            'w_ih': torch.empty(4 * hidden, inp).uniform_(-0.35, 0.35),
            'w_hh': torch.empty(4 * hidden, hidden).uniform_(-0.45, 0.45),
            'b_ih': torch.empty(4 * hidden).uniform_(-0.3, 0.3),
            'b_hh': torch.empty(4 * hidden).uniform_(-0.3, 0.3),
        }
        for _ in range(2)
    ]
    x = torch.randn(batch, steps, inp).half().float()
    run('small', x, lens, params, store_weights=True)

    # --- wide: GLiNER's width from the shared generator ---------------------------------------
    batch, steps, inp, hidden, lens = 2, 12, 32, 384, [12, 7]
    params = [synthetic_weights(inp, hidden, WIDE_SEED, d) for d in (0, 1)]
    x = torch.randn(batch, steps, inp).half().float()
    run('wide', x, lens, params, store_weights=False)
    cases['wide']['seed'] = WIDE_SEED

    args.out.mkdir(parents=True, exist_ok=True)
    save_file(tensors, str(args.out / 'refs.safetensors'))
    meta = {
        'versions': {'torch': torch.__version__},
        'seed': SEED,
        'script': 'scripts/bench/encoder_oracle/lstm_refs.py',
        'cases': cases,
    }
    (args.out / 'refs.json').write_text(json.dumps(meta, indent=2, sort_keys=True) + '\n')
    write_manifest(args.out)
    print(f'wrote {len(cases)} cases, {len(tensors)} tensors to {args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
