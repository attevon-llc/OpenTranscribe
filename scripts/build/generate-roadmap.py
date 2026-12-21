#!/usr/bin/env python3
"""Generate docs-site/src/data/roadmap.json from GitHub issues.

The roadmap is DERIVED from the issue tracker, never hand-maintained: epic labels
supply the grouping, milestones supply the release, and issue state supplies the
progress. A hand-written roadmap goes stale the first time an issue moves, and this
repo has already been bitten by hand-maintained tables of version facts.

This emits DATA, not markup. `docs-site/src/pages/roadmap.tsx` renders it, so the
presentation can change without touching the generator and vice versa. An earlier
version emitted a large Markdown page with a Mermaid diagram; it was accurate but
unreadable — a wall of tables and a diagram five screens tall.

The docs deploy workflow (`.github/workflows/deploy-docs.yml`) regenerates it on every run
and on a daily schedule, so the published page self-heals. If the GitHub API is unreachable
that step only warns and the COMMITTED file is deployed, which may be stale. To refresh the
committed snapshot after a milestone or epic-label change:

    python3 scripts/build/generate-roadmap.py
    cd docs-site && npm run build

Requires an authenticated `gh`. ``--check`` exits 2 if the tracker and the checked-in data have
drifted; no workflow calls it, it is a manual drift probe.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

REPO = 'attevon-llc/OpenTranscribe'
OUT = Path(__file__).resolve().parent.parent.parent / 'docs-site' / 'src' / 'data' / 'roadmap.json'

#: Epic label suffix -> (display name, one-line scope).
#: A label missing here is surfaced in the output rather than silently dropped: an
#: unlabelled epic on the roadmap is indistinguishable from one nobody is working on.
EPICS: dict[str, tuple[str, str]] = {
    'rag-quality': ('RAG & Chat Quality', 'Retrieval, grounding, citations, summary search'),
    'frontend-ui': ('Frontend & UI', 'App surfaces, admin screens, and interface defects'),
    'search-infra': ('Search Infrastructure', 'Indexing, reindex correctness, index drift'),
    'compliance': ('Security & Compliance', 'Hardening, data protection, certification'),
    'platform-ops': ('Platform & Operations', 'Build, deploy, workers, GPU tuning, governance'),
    'data-safety': (
        'Data Safety',
        'Recoverable delete, per-user hide, ownership transfer, delayed erase',
    ),
    'document-ingestion': ('Document Ingestion', 'Documents as first-class library items'),
    'speaker-persona': ('Speaker Intelligence', 'Voiceprints, personas, cross-file identity'),
    'llm-providers': ('LLM Providers', 'Provider integrations and configuration'),
    'native-diarizer': ('Native Diarizer', 'Rust/ONNX diarization; retiring PyTorch/PyAnnote'),
    'meeting-capture': ('Meeting Capture', 'Meeting ingestion, calendar, pre-meeting briefs'),
    'public-demo': ('Public Demo', 'Read-only hosted demo deployment'),
    'asr-engines': ('ASR Engines', 'Alternative and native transcription engines'),
    'desktop': ('Desktop App', 'Standalone cross-platform application'),
    'test-suite-health': ('Test Suite Health', 'Coverage, gates, and verification matrices'),
    'docs-release-ops': ('Docs & Release Ops', 'Docs site, release pipeline, repo tooling'),
    'repo-hardening': ('Repository Hardening', 'Code standards, gates and structural cleanup'),
}

#: Release -> (headline, one-sentence summary). Keep the summary to a single
#: sentence: the prior art (Immich, GitHub's own roadmap) runs 10-15 words per item,
#: and the long-form rationale belongs in the linked issues, not here.
RELEASES: dict[str, tuple[str, str]] = {
    'v0.5.0': (
        'Ship what is already built',
        'Native diarization, corpus-scale chat, redaction and the identity overhaul, '
        'published without adding one more feature.',
    ),
    'v0.6.0': (
        'Interface polish, and chat measured',
        'A full UI pass over what v0.5.0 shipped, plus real metrics for search and '
        'chat answer quality instead of assumptions.',
    ),
    'v0.7.0': (
        'Run it in public',
        'The inert public demo, spend limits, alerting, signed images and data-safety '
        'controls, released together with the v0.8.0 and v0.10.0 themes.',
    ),
    'v0.8.0': (
        'Native inference, and small GPUs',
        'One native engine replaces the Python/PyTorch inference stack, with live '
        'transcription and on-demand playback, measured on the cards people actually have. '
        'Released as part of v0.7.0.',
    ),
    'v0.9.0': (
        'Federal government and FIPS',
        'The compliance posture public-sector deployment requires: HIPAA, SOC 2, '
        'GDPR, and real FIPS 140-3 module validation.',
    ),
    'v0.10.0': (
        'Bring your own model, and your own format',
        'Use the LLM you already pay for, and move transcripts in and out in the shape '
        'your workflow wants. Released as part of v0.7.0.',
    ),
    'v0.11.0': (
        'Document ingestion',
        'Re-land the document vertical as a release of its own, and make documents '
        'first-class in the gallery, search and chat.',
    ),
    'v0.12.0': (
        'The library knows things',
        'Intelligence across the corpus rather than within one file: who speaks, '
        'about what, how much, and what changed.',
    ),
    'v0.13.0': (
        'OpenTranscribe in your workflow',
        'Meetings arrive on their own, and other software can ask OpenTranscribe questions.',
    ),
    'v1.0.0': (
        'Commit to it',
        'Interfaces, platform support and performance become promises: native Apple '
        'Silicon support and a desktop application.',
    ),
}

RELEASE_ORDER = list(RELEASES)

#: Milestones that ship inside another version's tag. The v0.8.0 and v0.10.0 milestones are
#: released as v0.7.0, so they are never tagged on their own; without this they could only ever
#: read "complete", never "shipped".
ROLLED_INTO: dict[str, str] = {'v0.8.0': 'v0.7.0', 'v0.10.0': 'v0.7.0'}

#: now/next/later rather than dates. Immich's own community asked for exactly this
#: (immich-app/immich discussion #27924): it says what is being worked on without
#: committing to a date the project cannot honour.
STAGES = ['now', 'next', 'later']


def released_versions() -> set[str]:
    """Versions with a git tag, plus the milestones rolled into a tagged version.

    A milestone whose issues are all closed is COMPLETE, not SHIPPED — this repo
    currently has `VERSION` at v0.5.0 with no v0.5.0 tag, so inferring "shipped" from
    issue state alone would publish a release that does not exist. The tag is the only
    honest signal, so absence of git degrades to "complete", never to "shipped".
    """
    try:
        out = subprocess.run(
            ['git', 'tag', '--list', 'v*'], capture_output=True, text=True, check=True
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return set()
    tags = {line.strip() for line in out.splitlines() if line.strip()}
    return tags | {rolled for rolled, into in ROLLED_INTO.items() if into in tags}


def gh_issues() -> list[dict]:
    """Every issue carrying an ``epic:`` label, open or closed."""
    raw = subprocess.run(
        [
            'gh',
            'issue',
            'list',
            '--repo',
            REPO,
            '--state',
            'all',
            '--limit',
            '1000',
            '--json',
            'number,title,state,labels,milestone',
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    issues = []
    for issue in json.loads(raw):
        epics = [
            label['name'].removeprefix('epic:')
            for label in issue['labels']
            if label['name'].startswith('epic:')
        ]
        if epics:
            issue['epic'] = epics[0]
            issues.append(issue)
    return issues


def _release_sort_key(release: str) -> tuple:
    if release in RELEASE_ORDER:
        return (0, RELEASE_ORDER.index(release))
    return (1, release)


def _stage(release: str, total: int, closed: int, tagged: set[str], planned: dict) -> str:
    if release in tagged:
        return 'shipped'
    if total and closed == total:
        return 'complete'
    stage: str = planned.get(release, '')
    return stage


def build_data(issues: list[dict]) -> dict:
    """Group GitHub issues by milestone and status into the roadmap page data.

    Args:
        issues: Issue dicts as returned by the GitHub API.

    Returns:
        The nested structure the roadmap page renders.
    """
    grouped: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for issue in issues:
        milestone = (issue.get('milestone') or {}).get('title')
        if milestone is None:
            # Unscheduled work belongs on the roadmap only while it is still OPEN.
            # A CLOSED issue with no milestone is finished work that was never
            # attributed to a release — history, not plan. Including it rendered a
            # "Backlog — 17 of 18 complete" entry, which is nonsense: a backlog
            # cannot be complete.
            if issue['state'] == 'CLOSED':
                continue
            milestone = 'unscheduled'
        grouped[milestone][issue['epic']].append(issue)

    tagged = released_versions()

    # now/next/later is assigned over releases with work REMAINING. Counting a
    # finished release would push the active one to "next" and leave nothing marked
    # as in progress.
    def _remaining(release: str) -> bool:
        group = grouped[release]
        issues_in = [i for area in group.values() for i in area]
        return release not in tagged and any(i['state'] == 'OPEN' for i in issues_in)

    scheduled = [
        r for r in sorted(grouped, key=_release_sort_key) if r in RELEASES and _remaining(r)
    ]
    stage_for: dict[str, str] = {}
    for index, release in enumerate(scheduled):
        stage_for[release] = STAGES[index] if index < len(STAGES) else STAGES[-1]
    releases = []
    for release in sorted(grouped, key=_release_sort_key):
        headline, summary = RELEASES.get(release, ('', ''))
        areas = []
        total = closed_total = 0
        for epic in sorted(grouped[release], key=lambda e: EPICS.get(e, (e,))[0]):
            group = sorted(grouped[release][epic], key=lambda i: i['number'])
            closed = sum(1 for i in group if i['state'] == 'CLOSED')
            total += len(group)
            closed_total += closed
            name, scope = EPICS.get(epic, (epic, ''))
            areas.append(
                {
                    'key': epic,
                    'name': name,
                    'scope': scope,
                    'known': epic in EPICS,
                    'total': len(group),
                    'closed': closed,
                    'issues': [
                        {
                            'number': i['number'],
                            'title': i['title'],
                            'done': i['state'] == 'CLOSED',
                        }
                        for i in group
                    ],
                }
            )
        releases.append(
            {
                'version': release,
                'headline': headline,
                'summary': summary,
                'stage': _stage(release, total, closed_total, tagged, stage_for),
                'released': release in tagged,
                'scheduled': release in RELEASES,
                'total': total,
                'closed': closed_total,
                'areas': areas,
            }
        )

    return {
        'repo': REPO,
        'project': 'https://github.com/orgs/attevon-llc/projects/1',
        'releases': releases,
        'unmappedEpics': sorted({i['epic'] for i in issues} - set(EPICS)),
    }


def main() -> int:
    """Fetch issues, build the roadmap data and write it, or verify it in check mode."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--check',
        action='store_true',
        help='exit 2 if the generated data differs from what is checked in',
    )
    args = parser.parse_args()

    data = build_data(gh_issues())
    rendered = json.dumps(data, indent=2, ensure_ascii=False) + '\n'

    if args.check:
        current = OUT.read_text() if OUT.exists() else ''
        if current != rendered:
            print(
                f'{OUT} is out of date — run: python3 scripts/build/generate-roadmap.py',
                file=sys.stderr,
            )
            return 2
        print(f'{OUT} is up to date')
        return 0

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(rendered)
    counts = ', '.join(f'{r["version"]} {r["closed"]}/{r["total"]}' for r in data['releases'])
    print(f'wrote {OUT}\n  {counts}')
    if data['unmappedEpics']:
        print(f'  WARNING unmapped epic labels: {", ".join(data["unmappedEpics"])}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
