#!/usr/bin/env -S uv run --script
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "numpy==2.4.6",
#   "torch==2.11.0",
#   "torchaudio==2.11.0",
# ]
# ///
r"""O-ctc: ``torchaudio.functional.forced_align`` and ``merge_tokens`` on seeded cases (RF-AL).

    UV_CACHE_DIR=<repo>/.claude/tmp/uv-cache CUDA_VISIBLE_DEVICES= uv run --script \\
        scripts/bench/align_oracle/ctc_refs.py \\
        --out engine/crates/ot-engine-align/tests/fixtures/forced_align.json

The Rust port (``engine/crates/ot-engine-align/src/ctc.rs``) must return the same path bit for
bit. Each case is ``frames`` rows of ``width`` float32 log-probabilities (``log_softmax`` of
scaled Gaussian noise, some rows sharpened towards a target so the path is not arbitrary),
targets drawn with and without adjacent repeats, the blank at column 0 or elsewhere, and frame
counts from the tightest the targets allow (``T == L + repeats``) to several times more. The
output holds each case's inputs, the per-frame labels ``forced_align`` returns and the
``merge_tokens`` spans. CPU only; reruns are byte-equal.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import sys
from pathlib import Path
from typing import Any

SEED = 20261206
CASES = 64


def refuse_gpu() -> None:
    """The oracle is CPU only."""
    if os.environ.get('CUDA_VISIBLE_DEVICES', '').strip():
        sys.exit('refused: run with CUDA_VISIBLE_DEVICES= (CPU oracle)')


def case(g: Any, k: int) -> dict:
    """Return one seeded case and torchaudio's alignment of it."""
    import torch
    import torchaudio.functional as F

    width = int(torch.randint(3, 34, (1,), generator=g))
    blank = 0 if k % 3 else int(torch.randint(0, width, (1,), generator=g))
    labels = [c for c in range(width) if c != blank]
    length = int(torch.randint(1, 12, (1,), generator=g))
    targets = [labels[int(torch.randint(0, len(labels), (1,), generator=g))]]
    for _ in range(length - 1):
        repeat = len(labels) == 1 or float(torch.rand(1, generator=g)) < 0.2
        nxt = (
            targets[-1] if repeat else labels[int(torch.randint(0, len(labels), (1,), generator=g))]
        )
        targets.append(nxt)
    repeats = sum(1 for a, b in itertools.pairwise(targets) if a == b)
    need = length + repeats
    frames = need + int(torch.randint(0, 3 * need + 2, (1,), generator=g)) * (k % 4 != 0)
    scale = 1.0 + 4.0 * float(torch.rand(1, generator=g))
    logits = scale * torch.randn(frames, width, generator=g)
    for t in range(frames):  # sharpen a monotone guess so paths have structure
        logits[t, targets[min(length - 1, t * length // frames)]] += 2.0
    log_probs = torch.log_softmax(logits, dim=-1).to(torch.float32)
    tgt = torch.tensor([targets], dtype=torch.int32)
    path, scores = F.forced_align(log_probs.unsqueeze(0), tgt, blank=blank)
    spans = F.merge_tokens(path[0], scores[0].exp(), blank=blank)
    return {
        'width': width,
        'frames': frames,
        'blank': blank,
        'targets': targets,
        'log_probs': [float(v) for v in log_probs.flatten().tolist()],
        'labels': [int(v) for v in path[0].tolist()],
        'spans': [[s.token, s.start, s.end] for s in spans],
    }


def main() -> None:
    """Write the cases to ``--out``."""
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()
    refuse_gpu()

    import torch
    import torchaudio

    torch.set_num_threads(1)
    g = torch.Generator().manual_seed(SEED)
    doc = {
        'torchaudio': torchaudio.__version__.split('+')[0],
        'seed': SEED,
        'cases': [case(g, k) for k in range(CASES)],
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, separators=(',', ':')) + '\n')


if __name__ == '__main__':
    main()
