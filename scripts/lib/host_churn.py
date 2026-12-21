#!/usr/bin/env python3
"""Report containers and networks of OTHER projects that changed on this host in the last WINDOW s.

Chromium aborts every in-flight request when the host's network changes
(``net::ERR_NETWORK_CHANGED``), and each container start or stop adds or removes a veth
interface. When the request it aborts is a lazily imported SvelteKit route module, the page
never boots and an e2e test times out waiting for the app shell. On 2026-12-02 two crash-looping
containers of another project restarted every 60 s and failed 1-4 random browser tests per run
(item A16); the traces showed ``ERR_NETWORK_CHANGED`` then "Failed to fetch dynamically imported
module". ``scripts/test/e2e/run-e2e.sh`` calls this before any browser phase and refuses to run.

Usage:
    host_churn.py --exclude-project otfresh-rel-0-7-0 [--window 120] [--cause-check]

Prints one line per offending project (or bare container) and exits 1 when there are any, 0
when there are none, 2 when Docker cannot be asked (never to be read as "quiet").

``--cause-check`` checks the cause before the symptom. A udev rule that disables IPv6 on every new
host-side veth removes the address change Chromium reacts to when a container starts or stops.
The check excuses container churn only when such a rule is installed AND the newest host veth
(highest ifindex: the stack under test just created its own) shows ``disable_ipv6=1``. Anything
else falls through to the container check exactly as without the flag. host-churn-guard.sh passes
the flag by default (``OT_HOST_CHURN_CAUSE_CHECK=0`` turns it off): two smoke runs under a
container start/stop every 10 s showed zero ``ERR_NETWORK_CHANGED`` with the rule active
(measurement M-2, 2026-12-19).

The rule does not cover networks, so networks are checked with or without the flag. ``docker
network create`` gives the new bridge its IPv4 gateway address at once, which Chromium counts as a
network change like any other (D-069, 2026-12-21: a bridge created at 10:38:37.90 and removed 2.5 s
later, no container attached, matched 15 cancelled module loads of one e2e page boot). A removed
network leaves no record to read, so this sees creations only; keeping network churn away from a
running browser phase is the scheduler's job.
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

RULES_DIR = Path('/etc/udev/rules.d')
NET_DIR = Path('/sys/class/net')
IPV6_CONF_DIR = Path('/proc/sys/net/ipv6/conf')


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


_TIMESTAMP = re.compile(r'(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)?')


def _parse(ts: str) -> datetime.datetime | None:
    """Docker's RFC 3339 time (nanoseconds, ``Z`` or a local offset) in UTC; None if unset or odd."""
    if not ts or ts.startswith('0001-'):
        return None
    match = _TIMESTAMP.fullmatch(ts)
    if match is None:
        return None
    head, frac, zone = match.groups()
    offset = '+00:00' if zone in (None, 'Z') else zone
    value = datetime.datetime.fromisoformat(f'{head}.{((frac or "") + "000000")[:6]}{offset}')
    return value.astimezone(datetime.UTC)


def network_states() -> list[dict]:
    """``docker network inspect`` of every network on the host."""
    ids = subprocess.run(
        ['docker', 'network', 'ls', '-q'], capture_output=True, text=True, timeout=60, check=True
    ).stdout.split()
    if not ids:
        return []
    out = subprocess.run(
        ['docker', 'network', 'inspect', *ids],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    ).stdout
    return list(json.loads(out or '[]'))


def network_offenders(
    networks: list[dict], exclude_project: str, window_s: int, now: datetime.datetime
) -> dict[str, int]:
    """Networks outside ``exclude_project`` created within ``window_s``, by project or name."""
    cutoff = now - datetime.timedelta(seconds=window_s)
    counts: collections.Counter[str] = collections.Counter()
    for net in networks:
        labels = net.get('Labels') or {}
        owner = labels.get('com.docker.compose.project') or net.get('Name', '?')
        if owner == exclude_project:
            continue
        created = _parse(net.get('Created', ''))
        if created is not None and created >= cutoff:
            counts[owner] += 1
    return dict(counts)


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


def veth_ipv6_rule(rules_dir: Path) -> Path | None:
    """The udev rule file that sets ``disable_ipv6`` on new veth interfaces, if one is installed."""
    for rule in sorted(rules_dir.glob('*.rules')):
        try:
            lines = rule.read_text(encoding='utf-8').splitlines()
        except OSError:
            continue
        for line in lines:
            code = line.split('#', 1)[0]
            if 'veth' in code and 'disable_ipv6=1' in code and 'RUN' in code:
                return rule
    return None


def newest_veth(net_dir: Path) -> str | None:
    """The host veth with the highest ifindex (the most recently created one)."""
    best: tuple[int, str] | None = None
    for dev in net_dir.glob('veth*'):
        try:
            index = int((dev / 'ifindex').read_text(encoding='utf-8').strip())
        except (OSError, ValueError):
            continue
        if best is None or index > best[0]:
            best = (index, dev.name)
    return best[1] if best else None


def churn_cause_absent(rules_dir: Path, net_dir: Path, conf_dir: Path) -> tuple[bool, str]:
    """Whether host veths get no IPv6 address, so container churn cannot reach the browser.

    Returns ``(absent, reason)``. Both the rule and its effect on the newest veth are required:
    a rule file that udev never loaded leaves new veths at ``disable_ipv6=0``.
    """
    rule = veth_ipv6_rule(rules_dir)
    if rule is None:
        return False, f'no udev rule in {rules_dir} disables IPv6 on new veth interfaces'
    veth = newest_veth(net_dir)
    if veth is None:
        return False, f'{rule.name} is installed but no host veth exists to show its effect'
    try:
        value = (conf_dir / veth / 'disable_ipv6').read_text(encoding='utf-8').strip()
    except OSError as exc:
        return False, f'cannot read disable_ipv6 of {veth}: {exc}'
    if value != '1':
        return (
            False,
            f'{rule.name} is installed but the newest veth {veth} has disable_ipv6={value}',
        )
    return True, f'{rule.name} is active: the newest veth {veth} has disable_ipv6=1'


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; see the module docstring for the exit codes."""
    parser = argparse.ArgumentParser(prog='host_churn.py')
    parser.add_argument('--exclude-project', required=True)
    parser.add_argument('--window', type=int, default=120)
    parser.add_argument('--cause-check', action='store_true')
    args = parser.parse_args(argv)
    containers_excused = False
    if args.cause_check:
        containers_excused, reason = churn_cause_absent(RULES_DIR, NET_DIR, IPV6_CONF_DIR)
        if containers_excused:
            print(f'container churn cannot reach the browser: {reason}', file=sys.stderr)
        else:
            print(f'cause check did not pass ({reason}); checking for churn', file=sys.stderr)
    try:
        states = [] if containers_excused else container_states()
        networks = network_states()
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        print(f'could not inspect docker: {exc}', file=sys.stderr)
        return 2
    now = datetime.datetime.now(datetime.UTC)
    found = offenders(states, args.exclude_project, args.window, now)
    for owner, n in sorted(found.items()):
        print(f'{owner} ({n} container(s) started or stopped)')
    new_networks = network_offenders(networks, args.exclude_project, args.window, now)
    for owner, n in sorted(new_networks.items()):
        print(f'{owner} ({n} network(s) created)')
    return 1 if found or new_networks else 0


if __name__ == '__main__':
    sys.exit(main())
