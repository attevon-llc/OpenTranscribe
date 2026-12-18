"""Who and what produced a benchmark number: the commit, the GPU's name and its PCI bus id.

Every file the G2 harness writes carries this block (``run_identity``), so a number can never be
read without the card it ran on. Index 1 on this host is a different card with and without
``CUDA_DEVICE_ORDER=PCI_BUS_ID`` (issue #719), which is why the PCI bus id, not the index, is the
identity; the recorded ``cuda_device_order`` says which numbering the index came from.

Standard library only (``nvidia-smi --query-gpu`` documents ``index``, ``name`` and
``pci.bus_id``). ``nvidia-smi`` indexes in PCI bus order, the same numbering CUDA uses under
``CUDA_DEVICE_ORDER=PCI_BUS_ID``.

    python3 scripts/bench/bench_identity.py --gpu 1      # prints the identity block as JSON
    python3 scripts/bench/bench_identity.py --gpu 1 --extended [--project otfresh-ppc]

``--extended`` (the paper run, plan section 2.5) adds the host and card facts a timing needs to be
read later: driver and CUDA UMD versions, GPU UUID, VBIOS, power limit, application clocks, NUMA
node of the card, CPU model, cores and sockets, kernel, Docker version, frequency governor,
``/proc/loadavg``, the shared host lock owner files (``HOST_COORD_DIR``), and (with ``--project``) the image id and
repo digests of every container of a compose project. Reading the files and parsing ``nvidia-smi``
use the standard library only.

Exit 0 on success, 2 when the card or the commit cannot be resolved.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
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


_DETAIL_FIELDS = (
    'uuid',
    'vbios_version',
    'driver_version',
    'power.limit',
    'clocks.applications.graphics',
    'clocks.applications.memory',
    'memory.total',
)


def _na(cell: str) -> str | None:
    """``None`` for a cell nvidia-smi could not fill (``[N/A]``, ``[Requested functionality...]``)."""
    cell = cell.strip()
    return None if not cell or cell.startswith('[') else cell


def gpu_details(index: int, run: Runner = _run) -> dict[str, Any]:
    """UUID, VBIOS, driver, power limit, application clocks and the CUDA UMD version of a card."""
    cells = (
        run(
            [
                'nvidia-smi',
                f'--id={index}',
                f'--query-gpu={",".join(_DETAIL_FIELDS)}',
                '--format=csv,noheader',
            ]
        )
        .strip()
        .split(',')
    )
    if len(cells) != len(_DETAIL_FIELDS):
        raise IdentityError(f'unparseable nvidia-smi detail line: {cells!r}')
    detail: dict[str, Any] = {
        f.replace('.', '_'): _na(c) for f, c in zip(_DETAIL_FIELDS, cells, strict=True)
    }
    match = re.search(r'CUDA (?:UMD )?Version:\s*([\d.]+)', run(['nvidia-smi']))
    detail['cuda_umd_version'] = match.group(1) if match else None
    return detail


def _read(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding='utf-8').strip()
    except OSError:
        return None


def _sysfs_pci(pci_bus_id: str) -> str:
    """``00000000:04:00.0`` (nvidia-smi) to ``0000:04:00.0`` (sysfs)."""
    return pci_bus_id[-12:].lower()


def host_identity(
    pci_bus_id: str | None, run: Runner = _run, read: Callable[[str], str | None] = _read
) -> dict[str, Any]:
    """CPU, kernel, Docker, governor, load and the shared host lock owner files, as read now."""
    cpuinfo = read('/proc/cpuinfo') or ''
    models = re.findall(r'^model name\s*:\s*(.+)$', cpuinfo, re.MULTILINE)
    sockets = set(re.findall(r'^physical id\s*:\s*(\d+)$', cpuinfo, re.MULTILINE))
    try:
        docker = run(['docker', 'version', '--format', '{{.Server.Version}}']).strip()
    except IdentityError:
        docker = None
    coord = os.environ.get('HOST_COORD_DIR', '').strip()
    home = str(Path(coord).expanduser()) if coord else None
    return {
        'cpu_model': models[0].strip() if models else None,
        'cpu_threads': len(models),
        'cpu_sockets': len(sockets) or None,
        'kernel': platform.release(),
        'docker_version': docker,
        'cpu_governor': read('/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor'),
        'loadavg': read('/proc/loadavg'),
        'gpu_numa_node': read(f'/sys/bus/pci/devices/{_sysfs_pci(pci_bus_id)}/numa_node')
        if pci_bus_id
        else None,
        'heavy_lock_owner': read(f'{home}/heavy.lock.owner') if home else None,
        'overlap_owner': read(f'{home}/overlap.owner') if home else None,
    }


def stack_identity(project: str, run: Runner = _run) -> dict[str, Any]:
    """Image id and repo digests of each container of a compose project (``images``: service to id)."""
    rows = (
        run(
            [
                'docker',
                'ps',
                '--filter',
                f'label=com.docker.compose.project={project}',
                '--format',
                '{{.Label "com.docker.compose.service"}}\t{{.Image}}',
            ]
        )
        .strip()
        .splitlines()
    )
    images: dict[str, str] = {}
    digests: dict[str, list[str]] = {}
    for row in rows:
        service, _, image = row.partition('\t')
        if not service or not image:
            continue
        inspected = run(
            ['docker', 'image', 'inspect', '--format', '{{.Id}}\t{{json .RepoDigests}}', image]
        ).strip()
        image_id, _, repo = inspected.partition('\t')
        images[service] = image_id
        digests[service] = json.loads(repo) if repo else []
    return {'project': project, 'images': images, 'repo_digests': digests}


def extended_identity(
    gpu_index: int,
    project: str | None = None,
    environ: dict[str, str] | None = None,
    run: Runner = _run,
) -> dict[str, Any]:
    """``run_identity`` plus the card detail, the host facts and (with ``project``) the stack."""
    base = run_identity(gpu_index, environ, run)
    pci = base['gpu']['pci_bus_id'] if base['gpu'] else None
    base['gpu_detail'] = gpu_details(gpu_index, run)
    base['host'] = host_identity(pci, run)
    if project:
        base['stack'] = stack_identity(project, run)
    return base


def main(argv: list[str] | None = None) -> int:
    """Collect the bench identity record and write it as JSON."""
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--gpu', type=int, help='GPU index (nvidia-smi / PCI order); omit for CPU-only')
    ap.add_argument(
        '--extended', action='store_true', help='add card, host and stack facts (paper run)'
    )
    ap.add_argument('--project', help='with --extended: compose project whose images are recorded')
    args = ap.parse_args(argv)
    try:
        doc = (
            extended_identity(args.gpu, args.project)
            if args.extended and args.gpu is not None
            else run_identity(args.gpu)
        )
        print(json.dumps(doc, indent=2, sort_keys=True))
    except IdentityError as exc:
        print(f'bench_identity: {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
