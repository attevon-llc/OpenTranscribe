#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "numpy==2.4.6",
#   "torch==2.11.0",
# ]
# ///
r"""PyTorch's own GELU of every FP16 value on CUDA: the oracle of the `wgelu_erf` kernel. GPU leg.

    CUDA_VISIBLE_DEVICES=1 uv run scripts/bench/wn_oracle/oracle_gelu_table.py \
        --out engine/crates/ot-whisper/tests/fixtures/gelu

`transformers`' Whisper applies ``nn.functional.gelu`` (exact erf) to FP16 activations on the GPU,
which PyTorch computes as ``x * 0.5 * (1 + erf(x * M_SQRT1_2))`` in FP32 with CUDA's ``erff`` and
rounds once to FP16 (WN plan section 5.2, step 2). Writes ``gelu_f16.bin``: the 65,536 FP16 output
bit patterns, little-endian ``u16``, indexed by the input's bit pattern (128 KiB);
``gelu_f16.json`` with the Python, torch and CUDA versions and the device name; and ``MANIFEST.sha256``.

A CPU table is not a substitute: on the CPU, PyTorch 2.11 rounds the FP16 GELU differently from
the FP32 expression rounded once on 13,943 of the 65,536 inputs, so the script refuses to run
without CUDA. Refuses GPU 0.
"""

from __future__ import annotations

import argparse
import platform
import sys
from pathlib import Path
from typing import Any

from wn_common import dump_json, refuse_forbidden_gpu, require_gpu_selection, write_manifest

TABLE = 'gelu_f16.bin'


def gelu_table() -> tuple[bytes, dict[str, Any]]:
    """``(table, facts)``: PyTorch's CUDA GELU of every FP16 bit pattern, as little-endian bytes."""
    import numpy as np
    import torch

    if not torch.cuda.is_available():
        sys.exit('refused: CUDA is not available; a CPU table is not the oracle (see --help)')
    device = torch.device('cuda', 0)
    bits = np.arange(65536, dtype=np.uint32).astype(np.uint16)
    x = torch.from_numpy(bits.view(np.float16)).to(device)
    y = torch.nn.functional.gelu(x)
    out = y.cpu().numpy().view(np.uint16).astype('<u2')
    facts = {
        'python': platform.python_version(),
        'torch': torch.__version__,
        'cuda': torch.version.cuda,
        'device': torch.cuda.get_device_name(device),
        'capability': list(torch.cuda.get_device_capability(device)),
        'entries': int(out.size),
    }
    return out.tobytes(), facts


def main() -> int:
    """Write the GELU table and its facts under ``--out`` and return the exit status."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--out', type=Path, required=True, help='directory for the table')
    args = parser.parse_args()
    require_gpu_selection()
    refuse_forbidden_gpu()
    table, facts = gelu_table()
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / TABLE).write_bytes(table)
    dump_json(args.out / 'gelu_f16.json', facts)
    write_manifest(args.out)
    print(f'wrote {args.out / TABLE} ({len(table)} bytes) on {facts["device"]}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
