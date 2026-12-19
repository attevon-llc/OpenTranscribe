#!/usr/bin/env python3
"""How many OpenTranscribe engine stacks a booked GPU can hold.

    slots(card) = floor((total_mib - foreign_used_mib - reserve_mib) / OT_ENGINE_SLOT_MIB)

``foreign_used_mib`` is the memory of GPU processes that do not belong to an OpenTranscribe
container. A card with no foreign use always holds at least one stack, so the 12 GB 3080 Ti keeps
its single slot (two engines on it ran out of VRAM on 2026-12-02); the engine's own
``gpu.vram_budget_mb`` caps what that stack takes.

Only booked cards are usable. ``OT_GPU_BOOKED`` lists them by index or UUID (default ``1``). GPU 0
runs another project's work and is refused even when listed, unless ``OT_GPU0_RELAY_REF`` carries
the relay message id of the booking. GPU 2 is usable only when listed.

Environment:
    OT_ENGINE_SLOT_MIB   VRAM per engine slot. Default 12720: measured peak engine VRAM 10,602 MiB
                         (M-1, 2026-12-19, one stack: idle 6.8 GiB, after first transcription ~10.4 GiB)
                         plus 20 % headroom.
    OT_GPU_RESERVE_MIB   headroom kept free per card (default 1024).
    OT_GPU_BOOKED        comma list of booked cards (default 1).
    OT_GPU0_RELAY_REF    relay booking reference that unlocks GPU 0.

Usage:
    gpu_slots.py slots <card>                  # prints the slot count; exit 3 when the card is refused
    gpu_slots.py check <card> --holders N      # exit 1 when N stacks exceed the slots
    gpu_slots.py allowed <card>                # exit 3 when the card is refused
  <card> is an nvidia-smi index or UUID. Tests pass --gpus-csv/--apps-csv files instead of nvidia-smi.
Exit codes: 0 ok, 1 over capacity, 2 cannot read the GPUs (never read as "no GPU use"), 3 refused.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

DEFAULT_SLOT_MIB = 12720
DEFAULT_RESERVE_MIB = 1024
DEFAULT_BOOKED = '1'
_CONTAINER_ID = re.compile(r'[0-9a-f]{64}')


class CardRefusedError(Exception):
    """The card is not usable for this run."""


@dataclasses.dataclass(frozen=True)
class Gpu:
    """One GPU as nvidia-smi reports it."""

    index: int
    uuid: str
    total_mib: int


def parse_gpus(csv_text: str) -> list[Gpu]:
    """Parse ``nvidia-smi --query-gpu=index,uuid,memory.total --format=csv,noheader,nounits``."""
    gpus = []
    for line in csv_text.splitlines():
        if line.strip():
            index, uuid, total = (part.strip() for part in line.split(','))
            gpus.append(Gpu(int(index), uuid, int(total)))
    return gpus


def foreign_used_by_uuid(apps_csv: str, ot_pids: set[int]) -> dict[str, int]:
    """Used MiB per GPU UUID of processes outside OpenTranscribe containers.

    Input is ``--query-compute-apps=gpu_uuid,pid,used_memory --format=csv,noheader,nounits``.
    """
    used: dict[str, int] = {}
    for line in apps_csv.splitlines():
        if not line.strip():
            continue
        uuid, pid, mib = (part.strip() for part in line.split(','))
        if int(pid) not in ot_pids:
            used[uuid] = used.get(uuid, 0) + int(mib)
    return used


def slots(gpu: Gpu, foreign_used_mib: int, env: Mapping[str, str] | None = None) -> int:
    """Engine stacks that fit on the card beside foreign use, at least one when it has none."""
    env = os.environ if env is None else env
    slot_mib = int(env.get('OT_ENGINE_SLOT_MIB') or DEFAULT_SLOT_MIB)
    reserve_mib = int(env.get('OT_GPU_RESERVE_MIB') or DEFAULT_RESERVE_MIB)
    count = max(0, (gpu.total_mib - foreign_used_mib - reserve_mib) // slot_mib)
    if foreign_used_mib == 0:
        return max(1, count)
    return count


def capacity_ok(
    gpu: Gpu, foreign_used_mib: int, holders: int, env: Mapping[str, str] | None = None
) -> bool:
    """True when ``holders`` stacks fit the card's slots."""
    return holders <= slots(gpu, foreign_used_mib, env)


def require_allowed(gpu: Gpu, env: Mapping[str, str] | None = None) -> Gpu:
    """Return the card, or raise CardRefusedError unless it is booked (GPU 0 also needs a relay reference)."""
    env = os.environ if env is None else env
    booked = {
        t.strip() for t in (env.get('OT_GPU_BOOKED') or DEFAULT_BOOKED).split(',') if t.strip()
    }
    if str(gpu.index) not in booked and gpu.uuid not in booked:
        raise CardRefusedError(
            f'GPU {gpu.index} is not booked (OT_GPU_BOOKED={",".join(sorted(booked))})'
        )
    if gpu.index == 0 and not env.get('OT_GPU0_RELAY_REF'):
        raise CardRefusedError(
            "GPU 0 runs another project's work: refused unless OT_GPU0_RELAY_REF names its relay booking"
        )
    return gpu


def find_gpu(gpus: list[Gpu], card: str) -> Gpu:
    """The GPU whose index or UUID is ``card``."""
    for gpu in gpus:
        if card in (str(gpu.index), gpu.uuid):
            return gpu
    raise CardRefusedError(f'no GPU {card} on this host')


def _run(cmd: list[str]) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30).stdout


def _ot_container_ids() -> set[str]:
    rows = _run(['docker', 'ps', '--no-trunc', '--format', '{{.ID}} {{.Image}}'])
    return {r.split()[0] for r in rows.splitlines() if 'opentranscribe' in r or 'ot-engine' in r}


def _ot_pids(apps_csv: str) -> set[int]:
    """GPU PIDs whose cgroup names an OpenTranscribe container."""
    ids = _ot_container_ids()
    pids = set()
    for line in apps_csv.splitlines():
        if not line.strip():
            continue
        pid = int(line.split(',')[1])
        try:
            found = set(
                _CONTAINER_ID.findall(Path(f'/proc/{pid}/cgroup').read_text(encoding='utf-8'))
            )
        except OSError:
            continue
        if found & ids:
            pids.add(pid)
    return pids


def _read(args: argparse.Namespace) -> tuple[list[Gpu], dict[str, int]]:
    if args.gpus_csv:
        gpus_csv = Path(args.gpus_csv).read_text(encoding='utf-8')
        apps_csv = Path(args.apps_csv).read_text(encoding='utf-8') if args.apps_csv else ''
        return parse_gpus(gpus_csv), foreign_used_by_uuid(apps_csv, set())
    gpus_csv = _run(
        ['nvidia-smi', '--query-gpu=index,uuid,memory.total', '--format=csv,noheader,nounits']
    )
    apps_csv = _run(
        [
            'nvidia-smi',
            '--query-compute-apps=gpu_uuid,pid,used_memory',
            '--format=csv,noheader,nounits',
        ]
    )
    return parse_gpus(gpus_csv), foreign_used_by_uuid(apps_csv, _ot_pids(apps_csv))


def main(argv: list[str] | None = None) -> int:
    """Run one of the subcommands; the exit codes are in the module docstring."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument('command', choices=('slots', 'check', 'allowed'))
    parser.add_argument('card')
    parser.add_argument('--holders', type=int, default=0)
    parser.add_argument('--gpus-csv', help='test input in place of nvidia-smi')
    parser.add_argument('--apps-csv', help='test input in place of nvidia-smi compute apps')
    args = parser.parse_args(argv)
    try:
        gpus, foreign = _read(args)
        gpu = find_gpu(gpus, args.card)
        require_allowed(gpu)
    except CardRefusedError as err:
        print(f'gpu_slots: {err}', file=sys.stderr)
        return 3
    except (OSError, subprocess.SubprocessError, ValueError) as err:
        print(f'gpu_slots: cannot read the GPUs: {err}', file=sys.stderr)
        return 2
    count = slots(gpu, foreign.get(gpu.uuid, 0))
    if args.command == 'slots':
        print(count)
    elif args.command == 'check' and not capacity_ok(gpu, foreign.get(gpu.uuid, 0), args.holders):
        print(
            f'gpu_slots: GPU {gpu.index} holds {count} stack(s), {args.holders} requested',
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
