#!/usr/bin/env python3
"""Every GitHub Actions ``uses:`` is pinned to a full commit SHA.

Scope: ``.github/workflows/*.y(a)ml`` and ``.github/actions/**/action.y(a)ml`` (and a root ``action.y(a)ml``).
Every ``uses: owner/repo[/path]@ref`` (steps and reusable-workflow jobs) must pin ``ref`` to a 40-hex commit
SHA, with a trailing ``# vX.Y.Z`` comment so a dependency bot can still bump it. ``./local`` paths and
``docker://image@sha256:<64 hex>`` are fine. A tag or branch can be moved by whoever controls the action
repository; a commit cannot. Resolve a tag with ``gh api repos/OWNER/REPO/git/ref/tags/TAG``.

There is no baseline: pin them all, then keep them pinned. A repo with no workflow files passes (the hook is
scoped to workflow paths). Standard library only; the check is line based, so it needs no YAML parser.
This does not judge what the pinned code does, and it does not check token permissions (run ``actionlint`` and
``zizmor`` for those).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

SHA_REF = re.compile(r'@[0-9a-f]{40}$')
DOCKER_DIGEST = re.compile(r'^docker://.+@sha256:[0-9a-f]{64}$')
VERSION_COMMENT = re.compile(r'#\s*v?\d')
USES_LINE = re.compile(
    r"""^\s*(?:-\s*)?["']?uses["']?\s*:\s*["']?(?P<ref>[^\s"'#]+)["']?\s*(?P<comment>#.*)?$"""
)


def workflow_files(root: Path) -> list[Path]:
    """Workflow, composite-action and root action files that exist under ``root``."""
    gh = root / '.github'
    found = [*gh.glob('workflows/*.yml'), *gh.glob('workflows/*.yaml')]
    found += [*gh.glob('actions/**/action.yml'), *gh.glob('actions/**/action.yaml')]
    found += [root / 'action.yml', root / 'action.yaml']
    return sorted({p for p in found if p.is_file()})


def is_local_or_docker(ref: str) -> bool:
    """True for a ``./local`` path or a ``docker://`` image."""
    return ref.startswith(('./', 'docker://'))


def is_pinned(ref: str) -> bool:
    """True when ``ref`` is local, a digest-pinned image or ``@<40 hex>``."""
    if ref.startswith('./'):
        return True
    if ref.startswith('docker://'):
        return bool(DOCKER_DIGEST.match(ref))
    return bool(SHA_REF.search(ref))


def findings_in(text: str) -> list[str]:
    """One message per ``uses:`` line that is unpinned or lacks a ``# vX.Y.Z`` comment."""
    out = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        m = USES_LINE.match(line)
        if not m:
            continue
        ref = m['ref']
        if not is_pinned(ref):
            out.append(f'line {lineno}: {ref} is not pinned to a full commit SHA')
        elif not is_local_or_docker(ref) and not (
            m['comment'] and VERSION_COMMENT.match(m['comment'])
        ):
            out.append(
                f'line {lineno}: {ref} has no `# vX.Y.Z` comment (a dependency bot reads it)'
            )
    return out


def repo_root() -> Path:
    """The git top level, or the working directory outside a repository."""
    out = subprocess.run(
        ['git', 'rev-parse', '--show-toplevel'], capture_output=True, text=True, check=False
    )
    return Path(out.stdout.strip()) if out.returncode == 0 else Path.cwd()


def main() -> int:
    """Command-line entry; returns the process exit code."""
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument('--root', type=Path, default=None, help='repository root (default: git)')
    args = parser.parse_args()
    root = args.root or repo_root()
    errors = []
    for path in workflow_files(root):
        try:
            text = path.read_text(encoding='utf-8')
        except (UnicodeDecodeError, OSError):
            errors.append(
                f'{path.relative_to(root)}: cannot be read (a guard that cannot scan fails closed)'
            )
            continue
        errors += [f'{path.relative_to(root).as_posix()}: {f}' for f in findings_in(text)]
    if errors:
        sys.stderr.write(
            'ERROR: pin every `uses:` to a 40-character commit SHA with a `# vX.Y.Z` comment\n'
            '(resolve a tag with: gh api repos/OWNER/REPO/git/ref/tags/TAG)\n'
        )
        sys.stderr.writelines(f'  {e}\n' for e in errors)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
