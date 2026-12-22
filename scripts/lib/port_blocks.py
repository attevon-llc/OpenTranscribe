#!/usr/bin/env python3
"""The one registry of host-port blocks for parallel OpenTranscribe stacks.

A block is an offset applied by the existing machinery: ``opentr.sh --port-offset`` for stacks
(it renumbers every ``FRESH_*_PORT_VARS`` entry) and the ``FRONTEND_PORT``..``OPENSEARCH_PORT``
environment for the scenario scripts. The port variables are READ from the launchers, never copied
here: ``opentr.sh``, ``scripts/lib/fresh-prod.sh`` and ``scripts/lib/embeddings-overlay.sh``.

Usage:
    port_blocks.py offset <block>   # print the offset; exit 2 for an unknown block
    port_blocks.py ports <block>    # print NAME=port for every published variable
    port_blocks.py probe <block>    # exit 1 and name each port already bound on this host
    port_blocks.py check            # exit 1 when two blocks would publish the same host port
    --repo DIR points at another checkout (default: the one holding this file).
The smoke-e block serves leg 2e (the model matrix) and the speed block the speed leg (the preliminary benchmark). The zap, wizard, validate, docs, ux, llm, rh-o and mut-1..mut-10 blocks serve the baseline scan, the
first-run wizard, the deployment validator, the capture and audit stacks, the real-model leg, the
offline scenario and the mutation stacks.
"""

from __future__ import annotations

import argparse
import errno
import re
import socket
import sys
from pathlib import Path

BLOCKS: dict[str, int] = {
    'stock': 0,
    'visual': 100,
    'adhoc-200': 200,  # styling-ab.sh, public-smoke.sh
    'check': 300,
    'test-1': 400,
    'test-2': 500,
    'test-3': 600,
    'test-4': 700,
    'smoke-b': 800,
    'smoke-c': 900,
    'smoke-d': 1000,
    'smoke-e': 11500,  # 2e: the Whisper and Parakeet model matrix; 2900 collides with mut-6's OpenSearch port
    'speed': 11600,  # speed leg: the preliminary engine benchmark on one card
    'rh-b-1': 1100,
    'rh-b-2': 1200,
    'rh-a-tiny': 1300,
    'rh-a-small': 1400,
    'rh-c': 1500,
    'pki': 1600,
    'zap': 1700,
    'wizard': 1800,
    'validate': 1900,
    'docs': 2000,
    'ux': 2100,
    'llm': 2200,
    'rh-o': 2300,
    'mut-1': 2400,
    'mut-2': 2500,
    'mut-3': 2600,
    'mut-4': 2700,
    'mut-5': 2800,
    'mut-6': 8000,
    'mut-7': 11100,
    'mut-8': 11200,
    'mut-9': 11300,
    'mut-10': 11400,
}

_SOURCES = ('opentr.sh', 'scripts/lib/fresh-prod.sh', 'scripts/lib/embeddings-overlay.sh')
# One-line arrays close on their own line; multi-line ones close on a line holding only ')' (the
# entries carry trailing comments with parentheses, so the first ')' is not the end).
_ARRAY = re.compile(r'^FRESH_[A-Z_]*PORT_VARS=\(([^\n]*\)[ \t]*$|\s*\n.*?^\))', re.S | re.M)
_ENTRY = re.compile(r'"([A-Z][A-Z_]*)=(\d+)"')


def stock_port_vars(repo: Path) -> list[tuple[str, int]]:
    """Every (variable, stock port) the launchers publish, in file order, without repeats."""
    seen: dict[str, int] = {}
    for source in _SOURCES:
        text = (repo / source).read_text(encoding='utf-8')
        for array in _ARRAY.finditer(text):
            for name, port in _ENTRY.findall(array.group(1)):
                seen.setdefault(name, int(port))
    return list(seen.items())


def block_ports(
    repo: Path, block: str, blocks: dict[str, int] | None = None
) -> list[tuple[str, int]]:
    """The (variable, host port) pairs a block publishes."""
    offset = (blocks or BLOCKS)[block]
    return [(name, port + offset) for name, port in stock_port_vars(repo)]


def overlaps(repo: Path, blocks: dict[str, int] | None = None) -> list[str]:
    """One line per host port two different (block, variable) pairs would both publish."""
    blocks = BLOCKS if blocks is None else blocks
    lines = []
    by_offset: dict[int, str] = {}
    for block, offset in blocks.items():
        if offset in by_offset:
            lines.append(f'{by_offset[offset]} and {block} use the same offset {offset}')
        by_offset.setdefault(offset, block)
    owners: dict[int, tuple[str, str]] = {}
    for block in blocks:
        for name, port in block_ports(repo, block, blocks):
            other = owners.get(port)
            if other is not None and other[0] != block:
                lines.append(f'port {port}: {other[0]}/{other[1]} and {block}/{name}')
            owners.setdefault(port, (block, name))
    return lines


def profile_gated(repo: Path) -> set[str]:
    """Variables opentr.sh renumbers but never binds without a profile (its preflight skips them too)."""
    text = (repo / 'opentr.sh').read_text(encoding='utf-8')
    block = re.search(r'^OT_PROFILE_GATED_PORT_VARS=\((.*?)^\)', text, re.S | re.M)
    return set(re.findall(r'"([A-Z][A-Z_]*)"', block.group(1))) if block else set()


def busy_ports(ports: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """The ports something on this host already listens on (a bind attempt: a listener on any address of the port refuses it)."""
    busy = []
    for name, port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(('127.0.0.1', port))
            except OSError as err:
                # Below 1024 a non-root probe gets EACCES: that says nothing about the port.
                if err.errno == errno.EADDRINUSE:
                    busy.append((name, port))
    return busy


def main(argv: list[str] | None = None) -> int:
    """Run a subcommand; exit codes are in the module docstring."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument('command', choices=('offset', 'ports', 'probe', 'check'))
    parser.add_argument('block', nargs='?')
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[2])
    args = parser.parse_args(argv)
    if args.command == 'check':
        found = overlaps(args.repo)
        print('\n'.join(found))
        return 1 if found else 0
    if args.block not in BLOCKS:
        print(
            f'port_blocks: unknown block {args.block!r} (known: {", ".join(BLOCKS)})',
            file=sys.stderr,
        )
        return 2
    if args.command == 'offset':
        print(BLOCKS[args.block])
        return 0
    ports = block_ports(args.repo, args.block)
    if args.command == 'ports':
        print('\n'.join(f'{name}={port}' for name, port in ports))
        return 0
    gated = profile_gated(args.repo)
    busy = busy_ports([(n, p) for n, p in ports if n not in gated])
    for name, port in busy:
        print(f'port_blocks: block {args.block}: {name}={port} is already bound', file=sys.stderr)
    return 1 if busy else 0


if __name__ == '__main__':
    sys.exit(main())
