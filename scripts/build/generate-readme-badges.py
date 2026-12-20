#!/usr/bin/env python3
"""Generate the badge block under the logo in ``README.md`` from values read out of the tree.

The block sits between ``<!-- BEGIN GENERATED -->`` and ``<!-- END GENERATED -->`` (lines the README
budget guard does not count). Row one is the project: latest release, licence, docs, workflow status,
OpenSSF Scorecard and Docker pulls. Row two is the stack and install paths, as static badges whose
text is parsed from the file that pins it (Python from ``backend/Dockerfile.prod``, FastAPI from
``backend/requirements.txt``, the Rust channel from ``engine/rust-toolchain.toml``, SvelteKit from
``frontend/package.json``), each linking to a docs page that must exist. A missing workflow file yields
no badge for it; a missing docs page or pin is an error, so the block cannot point nowhere.

    generate-readme-badges.py --write    rewrite the block in place
    generate-readme-badges.py --check    exit 1 when the block is out of date (the hook)

Badge formats: https://shields.io/badges, GitHub's "Adding a workflow status badge", and the OpenSSF
Scorecard badge (https://github.com/ossf/scorecard#scorecard-badge).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from urllib.parse import quote

REPO_ROOT = Path(__file__).resolve().parents[2]
BEGIN = '<!-- BEGIN GENERATED -->'
END = '<!-- END GENERATED -->'
DEFAULT_SLUG = 'attevon-llc/OpenTranscribe'
DOCS_URL = 'https://docs.opentranscribe.app'
DOCS_DIR = 'docs-site/docs'
ARCHITECTURE = 'developer-guide/architecture'
# (workflow file, badge label)
WORKFLOWS = (('pre-commit.yml', 'pre-commit'), ('codeql.yml', 'CodeQL'))
SCORECARD_FILE = 'scorecard.yml'


class BadgeError(Exception):
    """A pin cannot be read, or a link target page does not exist."""


def repo_slug(root: Path) -> str:
    """``owner/repo`` from the ``origin`` remote, or the project constant."""
    out = subprocess.run(
        ['git', '-C', str(root), 'remote', 'get-url', 'origin'],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    match = re.search(r'github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?$', out)
    return match.group(1) if match else DEFAULT_SLUG


def _read(root: Path, rel: str) -> str:
    try:
        return (root / rel).read_text(encoding='utf-8')
    except OSError as exc:
        msg = f'cannot read {rel}: {exc}'
        raise BadgeError(msg) from exc


def _match(root: Path, rel: str, pattern: str) -> re.Match[str]:
    found = re.search(pattern, _read(root, rel), re.MULTILINE)
    if not found:
        msg = f'{rel}: no match for {pattern}'
        raise BadgeError(msg)
    return found


def docker_image(root: Path) -> str:
    """The backend image repo, from the one home of the component to repo map."""
    result = subprocess.run(
        ['bash', str(root / 'scripts/security/security-scan.sh'), 'list-repos'],
        capture_output=True,
        text=True,
        check=False,
    )
    for row in result.stdout.splitlines():
        component, _, repo = row.partition('\t')
        if component == 'backend' and repo:
            return repo
    msg = 'scripts/security/security-scan.sh list-repos has no backend row'
    raise BadgeError(msg)


def _static(label: str, message: str, color: str) -> str:
    def esc(text: str) -> str:
        return quote(text.replace('-', '--').replace('_', '__'), safe='')

    return f'https://img.shields.io/badge/{esc(label)}-{esc(message)}-{color}'


def _link(root: Path, page: str) -> str:
    rel = f'{DOCS_DIR}/{page}.md'
    if not (root / rel).is_file():
        msg = f'link target {page} does not exist ({rel})'
        raise BadgeError(msg)
    return rel


def _badge(alt: str, image: str, link: str) -> str:
    return f'<a href="{link}"><img alt="{alt}" src="{image}"></a>'


def project_row(root: Path, slug: str) -> list[str]:
    """Row one: live badges whose values come from GitHub, Docker Hub and the OpenSSF."""
    repo = f'https://github.com/{slug}'
    row = [
        _badge('Release', f'https://img.shields.io/github/v/release/{slug}', f'{repo}/releases'),
        _badge('Licence', f'https://img.shields.io/github/license/{slug}', 'LICENSE'),
        _badge('Docs', _static('docs', 'opentranscribe.app', 'blue'), DOCS_URL),
    ]
    for name, label in WORKFLOWS:
        if (root / '.github/workflows' / name).is_file():
            workflow = f'{repo}/actions/workflows/{name}'
            row.append(_badge(label, f'{workflow}/badge.svg?branch=master', workflow))
    if (root / '.github/workflows' / SCORECARD_FILE).is_file():
        row.append(
            _badge(
                'OpenSSF Scorecard',
                f'https://api.scorecard.dev/projects/github.com/{slug}/badge',
                f'https://scorecard.dev/viewer/?uri=github.com/{slug}',
            )
        )
    image = docker_image(root)
    row.append(
        _badge(
            'Docker pulls',
            f'https://img.shields.io/docker/pulls/{image}',
            f'https://hub.docker.com/r/{image}',
        )
    )
    return row


def stack_row(root: Path) -> list[str]:
    """Row two: static badges whose text is parsed from the pin, each linking to a docs page."""
    python = _match(root, 'backend/Dockerfile.prod', r'^FROM python:(\d+\.\d+)').group(1)
    fastapi = _match(root, 'backend/requirements.txt', r'^fastapi==(\d+\.\d+)').group(1)
    channel = tomllib.loads(_read(root, 'engine/rust-toolchain.toml'))['toolchain']['channel']
    kit = json.loads(_read(root, 'frontend/package.json'))
    kit_spec = {**kit.get('dependencies', {}), **kit.get('devDependencies', {})}['@sveltejs/kit']
    kit_major = re.search(r'\d+', kit_spec)
    if not kit_major:
        msg = f'frontend/package.json: cannot read a major from {kit_spec!r}'
        raise BadgeError(msg)
    arch = _link(root, ARCHITECTURE)
    row = [
        _badge('Python', _static('Python', python, '3776AB'), arch),
        _badge('FastAPI', _static('FastAPI', fastapi, '009688'), arch),
        _badge('Rust engine', _static('Rust', str(channel), 'B7410E'), arch),
        _badge('SvelteKit', _static('SvelteKit', kit_major.group(0), 'FF3E00'), arch),
        _badge(
            'Docker Compose',
            _static('Docker', 'Compose', '2496ED'),
            _link(root, 'installation/docker-compose'),
        ),
    ]
    if (root / 'deploy/helm/opentranscribe/Chart.yaml').is_file():
        row.append(
            _badge('Helm', _static('Helm', 'chart', '0F1689'), _link(root, 'operations/kubernetes'))
        )
    row += [
        _badge(
            'Offline',
            _static('install', 'offline', '555555'),
            _link(root, 'installation/offline-installation'),
        ),
        _badge(
            'Windows installer',
            _static('installer', 'Windows', '0078D4'),
            _link(root, 'installation/offline-windows-installer'),
        ),
        _badge(
            'NVIDIA GPU',
            _static('GPU', 'NVIDIA', '76B900'),
            _link(root, 'installation/gpu-setup'),
        ),
    ]
    return row


def render(root: Path) -> str:
    """The generated block, markers included."""
    slug = repo_slug(root)
    rows = [project_row(root, slug), stack_row(root)]
    body = '\n  <br>\n'.join('  ' + '\n  '.join(row) for row in rows)
    return f'{BEGIN}\n<p align="center">\n{body}\n</p>\n{END}'


def splice(text: str, block: str) -> str:
    """``text`` with the block replaced, or inserted after the first closing ``</div>`` (the logo)."""
    start, stop = text.find(BEGIN), text.find(END)
    if start != -1 and stop > start:
        return text[:start] + block + text[stop + len(END) :]
    logo_end = text.find('</div>')
    if logo_end == -1:
        msg = f'README.md needs {BEGIN} and {END}, or a logo </div> to insert after'
        raise BadgeError(msg)
    cut = logo_end + len('</div>')
    return f'{text[:cut]}\n\n{block}{text[cut:]}'


def main(argv: list[str] | None = None) -> int:
    """Rewrite the block, or with ``--check`` report whether it is current."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='fail when the block is stale')
    mode.add_argument('--write', action='store_true', help='rewrite the block (default)')
    parser.add_argument('--root', type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    readme = args.root / 'README.md'
    try:
        current = readme.read_text(encoding='utf-8')
        wanted = splice(current, render(args.root))
    except (OSError, BadgeError) as exc:
        sys.stderr.write(f'error: {exc}\n')
        return 2
    if wanted == current:
        return 0
    if args.check:
        sys.stderr.write(
            'README.md badge block is out of date; run scripts/build/generate-readme-badges.py --write\n'
        )
        return 1
    readme.write_text(wanted, encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
