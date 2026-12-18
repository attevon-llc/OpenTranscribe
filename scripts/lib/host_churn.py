#!/usr/bin/env python3
"""Report containers of OTHER projects that started on this host in the last WINDOW seconds.

Chromium aborts every in-flight request when the host's network changes
(``net::ERR_NETWORK_CHANGED``), and each container start or stop adds or removes a veth
interface. When the request it aborts is a lazily imported SvelteKit route module, the page
never boots and an e2e test times out waiting for the app shell. On 2026-12-02 two crash-looping
containers of another project restarted every 60 s and failed 1-4 random browser tests per run
(item A16); the traces showed ``ERR_NETWORK_CHANGED`` then "Failed to fetch dynamically imported
module". ``scripts/test/e2e/run-e2e.sh`` calls this before any browser phase and refuses to run.

Usage:
    host_churn.py --exclude-project otfresh-rel-0-7-0 [--window 120]

Prints one line per offending project (or bare container) and exits 1 when there are any, 0
when there are none, 2 when Docker cannot be asked (never to be read as "quiet").
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import subprocess
import sys


def container_states() -> list[dict]:
    """``docker inspect`` of every container on the host, running or not."""
    ids = subprocess.run(
        ['docker', 'ps', '-aq'], capture_output=True, text=True, timeout=60, check=True
    ).stdout.split()
    if not ids:
        return []
    out = subprocess.run(
        ['docker', 'inspect', *ids], capture_output=True, text=True, timeout=120, check=False
    ).stdout
    return list(json.loads(out or '[]'))


def _parse(ts: str) -> datetime.datetime | None:
    if not ts or ts.startswith('0001-'):
        return None
    head, _, frac = ts.rstrip('Z').partition('.')
    try:
        value = datetime.datetime.fromisoformat(f'{head}.{(frac + "000000")[:6]}')
    except ValueError:
        return None
    return value.replace(tzinfo=datetime.UTC)


def offenders(
    states: list[dict], exclude_project: str, window_s: int, now: datetime.datetime
) -> dict[str, int]:
    """Containers outside ``exclude_project`` that started or stopped within ``window_s``.

    State timestamps, not ``docker events``: the daemon replays only a small buffer of recent
    events and healthcheck execs flood it, so a restart a few minutes old is already evicted
    (measured 2026-12-02: a container restarting every 60 s for an hour showed no start event).
    """
    cutoff = now - datetime.timedelta(seconds=window_s)
    counts: collections.Counter[str] = collections.Counter()
    for c in states:
        labels = (c.get('Config') or {}).get('Labels') or {}
        owner = labels.get('com.docker.compose.project') or c.get('Name', '?').lstrip('/')
        if owner == exclude_project:
            continue
        state = c.get('State') or {}
        moments = [_parse(state.get('StartedAt', '')), _parse(state.get('FinishedAt', ''))]
        if any(m is not None and m >= cutoff for m in moments):
            counts[owner] += 1
    return dict(counts)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; see the module docstring for the exit codes."""
    parser = argparse.ArgumentParser(prog='host_churn.py')
    parser.add_argument('--exclude-project', required=True)
    parser.add_argument('--window', type=int, default=120)
    args = parser.parse_args(argv)
    try:
        states = container_states()
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        print(f'could not inspect containers: {exc}', file=sys.stderr)
        return 2
    now = datetime.datetime.now(datetime.UTC)
    found = offenders(states, args.exclude_project, args.window, now)
    for owner, n in sorted(found.items()):
        print(f'{owner} ({n} container(s) started or stopped)')
    return 1 if found else 0


if __name__ == '__main__':
    sys.exit(main())
