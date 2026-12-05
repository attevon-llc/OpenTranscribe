"""Who and what produced a benchmark number: the commit, the GPU's name and its PCI bus id.

Every file the G2 harness writes carries this block (``run_identity``), so a number can never be
read without the card it ran on. Index 1 on this host is a different card with and without
``CUDA_DEVICE_ORDER=PCI_BUS_ID`` (issue #719), which is why the PCI bus id, not the index, is the
identity; the recorded ``cuda_device_order`` says which numbering the index came from.

Standard library only (``nvidia-smi --query-gpu`` documents ``index``, ``name`` and
``pci.bus_id``). ``nvidia-smi`` indexes in PCI bus order, the same numbering CUDA uses under
``CUDA_DEVICE_ORDER=PCI_BUS_ID``.

    python3 scripts/bench_identity.py --gpu 1      # prints the identity block as JSON

Exit 0 on success, 2 when the card or the commit cannot be resolved.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
_QUERY = ['nvidia-smi', '--query-gpu=index,name,pci.bus_id', '--format=csv,noheader']
_TIMEOUT_S = 15

Runner = Callable[[list[str]], str]


class IdentityError(Exception):
    """The commit or the card cannot be resolved; a number without them is not recorded."""


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, check=True, timeout=_TIMEOUT_S
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise IdentityError(f'{cmd[0]} failed: {exc}') from exc


def parse_gpus(csv_text: str) -> dict[int, dict[str, str]]:
    """``index, name, pci.bus_id`` lines to ``{index: {name, pci_bus_id}}``."""
    gpus: dict[int, dict[str, str]] = {}
    for line in csv_text.strip().splitlines():
        parts = [p.strip() for p in line.split(',')]
        if len(parts) != 3 or not parts[0].isdigit() or not parts[2]:
            raise IdentityError(f'unparseable nvidia-smi line: {line!r}')
        gpus[int(parts[0])] = {'name': parts[1], 'pci_bus_id': parts[2]}
    return gpus


def gpu_identity(index: int, run: Runner = _run) -> dict[str, Any]:
    """Name and PCI bus id of GPU ``index``; raises when the card does not exist."""
    gpus = parse_gpus(run(_QUERY))
    if index not in gpus:
        raise IdentityError(f'GPU {index} not found; nvidia-smi lists {sorted(gpus)}')
    return {'index': index, **gpus[index]}


def git_commit(run: Runner = _run) -> str:
    """The commit of the checkout the harness runs from, with ``+dirty`` for a modified tree."""
    head = run(['git', '-C', str(REPO), 'rev-parse', 'HEAD']).strip()
    dirty = run(['git', '-C', str(REPO), 'status', '--porcelain', '--untracked-files=no']).strip()
    return f'{head}+dirty' if dirty else head


def run_identity(
    gpu_index: int | None, environ: dict[str, str] | None = None, run: Runner = _run
) -> dict[str, Any]:
    """The block every harness output embeds. ``gpu_index=None`` records a CPU-only run."""
    env = os.environ if environ is None else environ
    return {
        'commit': git_commit(run),
        'gpu': None if gpu_index is None else gpu_identity(gpu_index, run),
        'cuda_device_order': env.get('CUDA_DEVICE_ORDER', ''),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--gpu', type=int, help='GPU index (nvidia-smi / PCI order); omit for CPU-only')
    args = ap.parse_args(argv)
    try:
        print(json.dumps(run_identity(args.gpu), indent=2, sort_keys=True))
    except IdentityError as exc:
        print(f'bench_identity: {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
