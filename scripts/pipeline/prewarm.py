"""Make the upgrade-source images local before the rehearsal's B scenarios start.

The rehearsal stages each source release with ``pull_policy: missing``
(scripts/release-tests/lib/upgrade-phases-setup.sh), so an absent image is downloaded inside the
scenario's wall time. This pulls what is absent first, from the same source list the scenarios use
(``test-upgrade.sh --list-sources``). An image already local is never pulled again unless it is no
longer the one recorded here (``.test-matrix/pipeline/prewarm.json``, image id per reference).

    python3 scripts/pipeline/prewarm.py [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RECORD = REPO / '.test-matrix' / 'pipeline' / 'prewarm.json'
LIST_SOURCES = ['scripts/release-tests/test-upgrade.sh', '--yes', '--list-sources']
SERVICES = ('backend', 'frontend')
#: ``docker <args>`` -> (exit code, stdout).
Docker = Callable[[list[str]], tuple[int, str]]


def run_docker(args: list[str]) -> tuple[int, str]:
    """One bounded docker call; a missing docker binary is exit 127."""
    try:
        done = subprocess.run(
            ['docker', *args], capture_output=True, text=True, check=False, timeout=1500
        )
    except (OSError, subprocess.SubprocessError):
        return 127, ''
    return done.returncode, done.stdout.strip()


def sources(repo: Path = REPO) -> list[str]:
    """The upgrade-source versions, newest first (the first column of ``--list-sources``)."""
    done = subprocess.run(
        LIST_SOURCES, cwd=repo, capture_output=True, text=True, check=False, timeout=300
    )
    return [line.split()[0] for line in done.stdout.splitlines() if line.strip()]


def references(versions: list[str], environ: dict[str, str] | None = None) -> list[str]:
    """Image references of the backend and frontend of each source version."""
    user = (os.environ if environ is None else environ).get('DOCKERHUB_USERNAME') or 'davidamacey'
    return [f'{user}/opentranscribe-{svc}:{v}' for v in versions for svc in SERVICES]


def ensure(refs: list[str], docker: Docker, record_path: Path) -> list[str]:
    """Pull every reference not local or no longer the recorded image; returns the ones that failed."""
    try:
        recorded = json.loads(record_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        recorded = {}
    failed: list[str] = []
    for ref in refs:
        code, image_id = docker(['image', 'inspect', ref, '--format', '{{.Id}}'])
        if code == 0 and image_id and recorded.get(ref, image_id) == image_id:
            sys.stdout.write(f'present {ref}\n')
        else:
            sys.stdout.write(f'pull    {ref}\n')
            if docker(['pull', '-q', ref])[0] != 0:
                failed.append(ref)
                continue
            code, image_id = docker(['image', 'inspect', ref, '--format', '{{.Id}}'])
        if code == 0 and image_id:
            recorded[ref] = image_id
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_text(json.dumps(recorded, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return failed


def main(argv: list[str] | None = None) -> int:
    """Pull the missing upgrade-source images; exit 1 when one cannot be pulled."""
    parser = argparse.ArgumentParser(prog='prewarm.py', description=__doc__.split('\n')[0])
    parser.add_argument('--dry-run', action='store_true', help='print the references only')
    args = parser.parse_args(argv)
    refs = references(sources())
    if args.dry_run or not refs:
        sys.stdout.write(''.join(f'{r}\n' for r in refs) or 'no upgrade sources\n')
        return 0
    failed = ensure(refs, run_docker, RECORD)
    for ref in failed:
        sys.stderr.write(f'could not pull {ref}\n')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
