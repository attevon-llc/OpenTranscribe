#!/usr/bin/env python3
"""Which changed paths can NOT invalidate a release stage's evidence.

The policy lives in release-criteria.yaml under `evidence_neutral_paths:` (stage -> globs).
70-tag.sh pipes `git diff --name-only <evidence-sha> HEAD` in on stdin.

Usage:  evidence_neutral.py <stage> [--criteria PATH] [--reuse] < paths
With --reuse the `evidence_reuse_paths:` globs (paths that never reach an image) count as neutral
too; the CALLER must then also prove the image IDs and scripts/release-tests are unchanged (L1).
Exit:   0 every path is neutral for <stage>; 1 prints the FIRST offending path; 2 misuse.

Glob rules, deliberately tiny: `dir/**` matches anything under `dir/`; any other pattern
is an fnmatch pattern that must match the whole path and cannot cross a `/` (so `*.md`
is repo-root markdown only, never `backend/README.md`). A leading `**/` matches the basename
at ANY depth, root included (`**/CLAUDE.md` is every CLAUDE.md in the tree).
"""

from __future__ import annotations

import argparse
import fnmatch
import sys
from pathlib import Path

import yaml

DEFAULT_CRITERIA = Path(__file__).resolve().parent / 'release-criteria.yaml'


def matches(pattern: str, path: str) -> bool:
    """Return True when a repo path matches a policy glob (``**/name``, ``dir/**`` or fnmatch)."""
    if pattern.startswith('**/') and '/' not in pattern[3:]:
        return fnmatch.fnmatchcase(path.rsplit('/', 1)[-1], pattern[3:])
    if pattern.endswith('/**'):
        return path.startswith(pattern[:-2])
    return path.count('/') == pattern.count('/') and fnmatch.fnmatchcase(path, pattern)


def load_policy(criteria: Path) -> dict[str, list[str]]:
    """Load the paths that never invalidate a stage's evidence, by stage."""
    doc = yaml.safe_load(criteria.read_text(encoding='utf-8'))
    policy: dict[str, list[str]] = doc['evidence_neutral_paths']
    return policy


def load_reuse_policy(criteria: Path) -> dict[str, list[str]]:
    """Load extra paths per stage that allow earlier evidence to be reused."""
    doc = yaml.safe_load(criteria.read_text(encoding='utf-8'))
    reuse: dict[str, list[str]] = doc.get('evidence_reuse_paths') or {}
    return reuse


def first_offender(
    stage: str,
    paths: list[str],
    policy: dict[str, list[str]],
    reuse: dict[str, list[str]] | None = None,
) -> str | None:
    """Return the first changed path no policy glob covers for the stage, or None."""
    globs = policy[stage] + (reuse or {}).get(stage, [])
    for path in paths:
        if not any(matches(g, path) for g in globs):
            return path
    return None


def main(argv: list[str]) -> int:
    """Decide whether changed paths leave a stage's evidence valid; return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage')
    parser.add_argument('--criteria', type=Path, default=DEFAULT_CRITERIA)
    parser.add_argument('--reuse', action='store_true')
    args = parser.parse_args(argv)
    try:
        policy = load_policy(args.criteria)
        reuse = load_reuse_policy(args.criteria) if args.reuse else None
        offender = first_offender(
            args.stage, [p for p in sys.stdin.read().splitlines() if p], policy, reuse
        )
    except (KeyError, OSError, yaml.YAMLError) as exc:
        sys.stderr.write(f"evidence_neutral: cannot read policy for '{args.stage}': {exc!r}\n")
        return 2
    if offender is None:
        return 0
    print(offender)
    return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
