#!/usr/bin/env python3
r"""Record the image every service of a running stack runs, and later assert a stack runs the same.

Owner rule: images are built once and every check runs against those images. The pre-soak test
wave, the multi-GPU soak and the release checks are separate stack starts; without a record,
"the soak ran the images the wave tested" was build-cache luck that nothing checked. This tool
writes that record once (after the wave) and asserts it on every later start (the soak's
``start ... --no-build``), and the release ``test`` stage writes its ``tested-images.tsv`` with it.

The stack is resolved through compose labels by ``scripts/lib/stack_target.py`` (``--fresh NAME``
or ``--project P``), never by container name. The image is the container's ``.Image`` (the image
ID it was created from; Docker ``container inspect``), not the tag, because a tag can be moved.

Usage::

    stack-images.py record (--fresh NAME | --project P) --out FILE
    stack-images.py assert (--fresh NAME | --project P) --in FILE [--require SVC,SVC]
    stack-images.py show   (--fresh NAME | --project P)

Record format (TSV, one row per service, sorted)::

    # project=<P> sha=<HEAD> when=<UTC>
    <service>\t<image id>\t<image reference the container names>

``assert`` checks every running service that the record names. A service running a different
image ID is a failure; a recorded service that is not running is listed (an overlay the later
start did not bring up) and is a failure only if ``--require`` names it (default:
``backend,ot-engine``, the two images the GPU work runs). A running service the record does not
name is listed and unchecked.

Exit: 0 match/recorded · 1 a service runs a different image · 2 misuse · 3 could not check (no
stack, docker failed, required service absent, nothing comparable).
"""

from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
STACK_TARGET = HERE.parent / 'lib' / 'stack_target.py'
DEFAULT_REQUIRED = 'backend,ot-engine'
EXIT_MISMATCH = 1
EXIT_MISUSE = 2
EXIT_NOT_MEASURED = 3


class NotMeasuredError(Exception):
    """The stack or docker could not be read, so nothing was compared."""


def _run(argv: list[str]) -> str:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NotMeasuredError(f'{argv[0]} did not run: {exc}') from exc
    if proc.returncode != 0:
        raise NotMeasuredError(
            f'{" ".join(argv[:3])} exited {proc.returncode}: {proc.stderr.strip()[:300]}'
        )
    return proc.stdout


def resolve_project(fresh: str | None, project: str | None) -> str:
    """The compose project to read: ``--project`` as given, ``--fresh`` through stack_target.py."""
    if project:
        return project
    out = _run(
        [sys.executable, str(STACK_TARGET), 'resolve', '--fresh', str(fresh), '--print', 'project']
    )
    name = out.strip().splitlines()[-1] if out.strip() else ''
    if not name:
        raise NotMeasuredError(f'stack_target.py resolved no project for --fresh {fresh}')
    return name


def snapshot(project: str) -> dict[str, tuple[str, str]]:
    """``service -> (image id, image reference)`` for every running container of the project."""
    listing = _run(
        [
            'docker',
            'ps',
            '--filter',
            f'label=com.docker.compose.project={project}',
            '--format',
            '{{.ID}}\t{{.Label "com.docker.compose.service"}}\t{{.Image}}',
        ]
    )
    rows = [line.split('\t') for line in listing.splitlines() if line.strip()]
    if not rows:
        raise NotMeasuredError(f'no running container carries com.docker.compose.project={project}')
    services: dict[str, tuple[str, str]] = {}
    for cid, service, ref in rows:
        image_id = _run(['docker', 'inspect', '--format', '{{.Image}}', cid]).strip()
        if not image_id:
            raise NotMeasuredError(f'docker inspect gave no image for {cid} ({service})')
        seen = services.get(service)
        if seen and seen[0] != image_id:
            raise NotMeasuredError(
                f'service {service} runs two images at once ({seen[0]}, {image_id})'
            )
        services[service] = (image_id, ref)
    return services


def read_record(path: Path) -> dict[str, str]:
    """``service -> image id`` from a record file (comment lines skipped)."""
    record: dict[str, str] = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        fields = line.split('\t')
        if len(fields) < 2 or not fields[1]:
            raise NotMeasuredError(f'{path}: malformed row {line!r}')
        record[fields[0]] = fields[1]
    if not record:
        raise NotMeasuredError(f'{path} names no service')
    return record


def write_record(path: Path, project: str, services: dict[str, tuple[str, str]]) -> None:
    """Write the record atomically, so a half-written file never reads as a complete one."""
    sha = subprocess.run(
        ['git', '-C', str(HERE.parent.parent), 'rev-parse', 'HEAD'],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    when = dt.datetime.now(dt.UTC).strftime('%Y-%m-%dT%H:%M:%SZ')
    lines = [f'# project={project} sha={sha or "unknown"} when={when}']
    lines += [f'{svc}\t{img}\t{ref}' for svc, (img, ref) in sorted(services.items())]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    tmp.replace(path)


def compare(
    record: dict[str, str], running: dict[str, tuple[str, str]], required: list[str]
) -> tuple[int, list[str]]:
    """Return ``(exit code, report lines)`` for a recorded set against a running one."""
    report: list[str] = []
    mismatched = matched = 0
    for svc, want in sorted(record.items()):
        have = running.get(svc)
        if have is None:
            report.append(f'ABSENT    {svc} (recorded {want[:19]}, not running)')
        elif have[0] != want:
            mismatched += 1
            report.append(f'MISMATCH  {svc}: runs {have[0][:19]} ({have[1]}), recorded {want[:19]}')
        else:
            matched += 1
            report.append(f'MATCH     {svc} {want[:19]}')
    report.extend(
        f'UNCHECKED {svc} (not in the record)' for svc in sorted(set(running) - set(record))
    )
    missing = [svc for svc in required if svc not in running or svc not in record]
    if mismatched:
        return EXIT_MISMATCH, report
    if missing:
        report.append(
            f'NOT MEASURED: required service(s) not both recorded and running: {", ".join(missing)}'
        )
        return EXIT_NOT_MEASURED, report
    if matched == 0:
        report.append('NOT MEASURED: no recorded service is running')
        return EXIT_NOT_MEASURED, report
    return 0, report


def build_parser() -> argparse.ArgumentParser:
    """The record / assert / show command line."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest='action', required=True)
    for name in ('record', 'assert', 'show'):
        p = sub.add_parser(name)
        target = p.add_mutually_exclusive_group(required=True)
        target.add_argument('--fresh', help='fresh deployment name (opentr.sh --fresh)')
        target.add_argument('--project', help='compose project name')
        if name == 'record':
            p.add_argument('--out', type=Path, required=True)
        if name == 'assert':
            p.add_argument('--in', dest='infile', type=Path, required=True)
            p.add_argument(
                '--require',
                default=DEFAULT_REQUIRED,
                help=f'comma list (default {DEFAULT_REQUIRED})',
            )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run one action; the return value is the exit code documented above."""
    args = build_parser().parse_args(argv)
    try:
        project = resolve_project(args.fresh, args.project)
        running = snapshot(project)
        if args.action == 'show':
            for svc, (img, ref) in sorted(running.items()):
                print(f'{svc}\t{img}\t{ref}')
            return 0
        if args.action == 'record':
            write_record(args.out, project, running)
            print(f'recorded {len(running)} service image(s) of {project} -> {args.out}')
            return 0
        record = read_record(args.infile)
    except NotMeasuredError as exc:
        print(f'NOT MEASURED: {exc}', file=sys.stderr)
        return EXIT_NOT_MEASURED
    required = [s for s in args.require.split(',') if s]
    code, report = compare(record, running, required)
    print(f'stack {project} against {args.infile}:')
    print('\n'.join(f'  {line}' for line in report))
    print(
        'PASS: every recorded service that runs, runs its recorded image'
        if code == 0
        else f'exit {code}'
    )
    return code


if __name__ == '__main__':
    sys.exit(main())
