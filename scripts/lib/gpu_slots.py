#!/usr/bin/env python3
"""How many OpenTranscribe engine stacks a booked GPU can hold, and what each slot runs.

    own(card)  = floor((total_mib - foreign_used_mib - reserve_mib) / slot_mib(card))
    lazy(card) = floor((total_mib - foreign_used_mib - reserve_mib - own * slot_mib) / 12720)
                 on a card of 20 GiB or more only; 0 on a smaller card or with OT_ENGINE_SLOT_MIB

An ``own`` slot runs the engine profile the card picks at start (engine/config/profiles/,
profile ``auto``). ``slot_mib(card)`` is what that profile needs, by the card's class:

    20 GiB or more  16384 MiB. The 24 and 48 GB profiles pin the Whisper slot, the streaming
                    model, speakrs, the gender classifier and the live diarizer's copy, and load
                    Parakeet v3 lazily (owner ruling D-061, one offline recognition model resident).
                    The slot holds that set with Parakeet v3 loaded: the engine's own validator
                    reported it at 15966 MB on the A6000 on 2026-12-20 when Parakeet was pinned
                    (14466 MB of pinned weights and workspaces, plus 512 MB for the PCM arena,
                    928 MB of headroom and 60 MB of live reserve); the pinned set alone now commits
                    12186 MB and Parakeet's 3780 MB lease comes on top. Rounded up to a whole GiB.
    smaller         12720 MiB. Models load lazily. The measured peak was 10,602 MiB (M-1,
                    2026-12-19, one stack: idle 6.8 GiB, ~10.4 GiB after the first
                    transcription), plus 20 % headroom.

A ``lazy`` slot (owner decision 2026-12-20) is what is left on a large card after its own slots,
sized like the small class: its stack runs the shipped lazy profile ``rtx3080ti-12g`` (the
measured 3080 Ti profile: no model pinned, kernel tier sm86 like the A6000) instead of the card's
pinned one. On the 48 GB A6000 (49140 MiB): 49140 - 1024 = 48116; two own slots take 32768 and
leave 15348, which holds one 12720 MiB lazy slot, so the card holds three stacks
(2 x 16384 + 12720 + 1024 = 46512 <= 49140). The 12 GB 3080 Ti holds one own slot and no lazy one.
``foreign_used_mib`` is the memory of GPU processes that do not belong to an OpenTranscribe
container. A card with no foreign use always holds at least one own slot, so the 12 GB 3080 Ti
keeps its single slot (two engines on it ran out of VRAM on 2026-12-02).

How the engine budgets VRAM (engine/crates/ot-engine-gpu/src/governor.rs): usable = vram_budget_mb
- headroom_mb - reserved_external_mb - pcm_arena_mb, and its effective budget is usable minus
whatever the card's other processes hold beyond reserved_external_mb (NVML). Every lease is also
checked against the device's free memory, so no engine leases past what the card has.

An own slot gets no override: unset, each engine takes the budget its card's profile gives (47620
on the A6000, 11908 on the 3080 Ti) and its governor takes the other stacks off it. One budget for
every stack cannot be right on two classes of card. On 2026-12-20, 12720 was over the 3080 Ti's
12288 total and 11264 was under the A6000's 15966: the engine refuses both. A per-stack share
of the card is wrong as well: the governor deducts the neighbours on top of it.

A lazy slot is the one exception, and ``slot_env`` names it. The lazy profile's own budget (11908)
beside two pinned stacks (about 32 GB) would leave its governor nothing to lease, so the slot
reserves its neighbours with the documented ENGINE_RESERVED_EXTERNAL_MB and raises the budget by
the same amount (OT_ENGINE__GPU__VRAM_BUDGET_MB):
    reserved = foreign_used_mib + the card's other slots (2 x 16384 = 32768 on the A6000)
    budget   = 11908 + reserved (44676 on the A6000, under its 49140 total)
    usable   = 44676 - 928 - 32768 - 512 = 10468, what the engine leases on the 3080 Ti itself.
Neighbours inside their slots take nothing off it; a neighbour past its slot shrinks it, never
the other way. ``engine config check`` on the v0.7.0 engine image: a6000-48g commits 15966 of
47620 MB; rtx3080ti-12g with this override commits 39735 of 44676 MB (6967 of its own plus the
32768 reserved), 42587 with the lazy Whisper loaded.

Only booked cards are usable. ``OT_GPU_BOOKED`` lists them by index or UUID (default ``1``). GPU 0
runs another project's work and is refused even when listed, unless ``OT_GPU0_RELAY_REF`` carries
the relay message id of the booking. GPU 2 is usable only when listed.

Environment:
    OT_ENGINE_SLOT_MIB   one slot size for every card, overriding the per-class sizes above (and
                         adding no lazy slot).
    OT_GPU_RESERVE_MIB   headroom kept free per card (default 1024).
    OT_GPU_BOOKED        comma list of booked cards (default 1).
    OT_GPU0_RELAY_REF    relay booking reference that unlocks GPU 0.

Usage:
    gpu_slots.py slots <card>                       # prints the slot count (own and lazy)
    gpu_slots.py layout <card>                      # prints each slot's kind: own or lazy
    gpu_slots.py check <card> --holders N [--lazy M]  # exit 1 when N stacks (M of them lazy) do not fit
    gpu_slots.py slot-env <card> --kind own|lazy    # KEY=VALUE lines a stack in that slot exports
    gpu_slots.py lazy-profile                       # the engine profile a lazy slot runs
    gpu_slots.py allowed <card>                     # exit 3 when the card is refused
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
import tomllib
from collections.abc import Mapping
from pathlib import Path

#: A card at least this large runs a profile that pins the Whisper slot (the 24 and 48 GB classes).
PINNED_CLASS_MIN_MIB = 20480
#: The pinned profile's 15966 MB with Parakeet v3 loaded (the engine's validator), rounded up to a
#: whole GiB.
PINNED_CLASS_SLOT_MIB = 16384
#: The lazy-loading profile's measured peak (M-1) plus 20 %.
LAZY_CLASS_SLOT_MIB = 12720
#: The shipped profile a lazy slot on a large card runs: no model pinned, kernel tier sm86.
LAZY_PROFILE = 'rtx3080ti-12g'
#: Slot kinds: the card's own profile, or the lazy profile beside the card's own slots.
OWN = 'own'
LAZY = 'lazy'
DEFAULT_RESERVE_MIB = 1024
_PROFILES = Path(__file__).resolve().parents[2] / 'engine' / 'config' / 'profiles'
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


def slot_mib(gpu: Gpu, env: Mapping[str, str] | None = None) -> int:
    """VRAM one engine stack needs on this card, by its class (``OT_ENGINE_SLOT_MIB`` overrides)."""
    env = os.environ if env is None else env
    override = env.get('OT_ENGINE_SLOT_MIB')
    if override:
        return int(override)
    if gpu.total_mib >= PINNED_CLASS_MIN_MIB:
        return PINNED_CLASS_SLOT_MIB
    return LAZY_CLASS_SLOT_MIB


def layout(
    gpu: Gpu, foreign_used_mib: int, env: Mapping[str, str] | None = None
) -> tuple[str, ...]:
    """Each slot of the card, own slots first: at least one own slot when it has no foreign use."""
    env = os.environ if env is None else env
    reserve_mib = int(env.get('OT_GPU_RESERVE_MIB') or DEFAULT_RESERVE_MIB)
    free_mib = max(0, gpu.total_mib - foreign_used_mib - reserve_mib)
    size = slot_mib(gpu, env)
    own = free_mib // size
    if foreign_used_mib == 0:
        own = max(1, own)
    lazy = 0
    if not env.get('OT_ENGINE_SLOT_MIB') and gpu.total_mib >= PINNED_CLASS_MIN_MIB:
        lazy = max(0, free_mib - own * size) // LAZY_CLASS_SLOT_MIB
    return (OWN,) * own + (LAZY,) * lazy


def slots(gpu: Gpu, foreign_used_mib: int, env: Mapping[str, str] | None = None) -> int:
    """Engine stacks that fit on the card beside foreign use, own and lazy slots together."""
    return len(layout(gpu, foreign_used_mib, env))


def capacity_ok(
    gpu: Gpu,
    foreign_used_mib: int,
    holders: int,
    env: Mapping[str, str] | None = None,
    lazy_holders: int = 0,
) -> bool:
    """True when ``holders`` stacks fit, ``lazy_holders`` of them on the lazy profile.

    A stack on the card's own profile needs an own slot; a lazy stack fits any slot.
    """
    kinds = layout(gpu, foreign_used_mib, env)
    return holders <= len(kinds) and holders - lazy_holders <= kinds.count(OWN)


def lazy_profile_budget_mib() -> int:
    """``gpu.vram_budget_mb`` of the lazy profile, read from its shipped file."""
    with (_PROFILES / f'{LAZY_PROFILE}.toml').open('rb') as fh:
        return int(tomllib.load(fh)['gpu']['vram_budget_mb'])


def slot_env(
    gpu: Gpu, foreign_used_mib: int, kind: str, env: Mapping[str, str] | None = None
) -> dict[str, str]:
    """What a stack in a ``kind`` slot of the card exports before it starts (header: lazy slot).

    An own slot exports nothing. A lazy slot runs the lazy profile, reserves foreign use plus
    the card's other slots, and raises its budget by that reservation, so its governor leases
    what the profile leases on its own card. Raises CardRefusedError when the card has no lazy slot.
    """
    if kind == OWN:
        return {}
    kinds = layout(gpu, foreign_used_mib, env)
    if kind != LAZY or LAZY not in kinds:
        raise CardRefusedError(f'GPU {gpu.index} has no {kind} slot (slots: {" ".join(kinds)})')
    others = kinds.count(OWN) * slot_mib(gpu, env) + (kinds.count(LAZY) - 1) * LAZY_CLASS_SLOT_MIB
    reserved = foreign_used_mib + others
    return {
        'OT_ENGINE_GPU_PROFILE': LAZY_PROFILE,
        'ENGINE_RESERVED_EXTERNAL_MB': str(reserved),
        'OT_ENGINE__GPU__VRAM_BUDGET_MB': str(lazy_profile_budget_mib() + reserved),
    }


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
    parser.add_argument(
        'command', choices=('slots', 'layout', 'check', 'slot-env', 'lazy-profile', 'allowed')
    )
    parser.add_argument('card', nargs='?', help='nvidia-smi index or UUID (all but lazy-profile)')
    parser.add_argument('--holders', type=int, default=0)
    parser.add_argument('--lazy', type=int, default=0, help='check: holders on the lazy profile')
    parser.add_argument('--kind', choices=(OWN, LAZY), default=OWN, help='slot-env: slot kind')
    parser.add_argument('--gpus-csv', help='test input in place of nvidia-smi')
    parser.add_argument('--apps-csv', help='test input in place of nvidia-smi compute apps')
    args = parser.parse_args(argv)
    if args.command == 'lazy-profile':
        print(LAZY_PROFILE)
        return 0
    if args.card is None:
        parser.error(f'{args.command} needs a card')
    try:
        gpus, foreign = _read(args)
        gpu = find_gpu(gpus, args.card)
        require_allowed(gpu)
        used = foreign.get(gpu.uuid, 0)
        kinds = layout(gpu, used)
        extra = slot_env(gpu, used, args.kind) if args.command == 'slot-env' else {}
    except CardRefusedError as err:
        print(f'gpu_slots: {err}', file=sys.stderr)
        return 3
    except (OSError, subprocess.SubprocessError, ValueError) as err:
        print(f'gpu_slots: cannot read the GPUs: {err}', file=sys.stderr)
        return 2
    if args.command == 'slots':
        print(len(kinds))
    elif args.command == 'layout':
        print(' '.join(kinds))
    elif args.command == 'slot-env':
        for key, value in extra.items():
            print(f'{key}={value}')
    elif args.command == 'check' and not capacity_ok(
        gpu, used, args.holders, lazy_holders=args.lazy
    ):
        print(
            f'gpu_slots: GPU {gpu.index} holds {len(kinds)} stack(s) ({" ".join(kinds)}), '
            f'{args.holders} requested ({args.lazy} lazy)',
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
