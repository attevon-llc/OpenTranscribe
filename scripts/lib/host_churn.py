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
    host_churn.py --exclude-project otfresh-rel-0-7-0 [--window 120] [--cause-check]

Prints one line per offending project (or bare container) and exits 1 when there are any, 0
when there are none, 2 when Docker cannot be asked (never to be read as "quiet").

``--cause-check`` checks the cause before the symptom. A udev rule that disables IPv6 on every new
host-side veth removes the address change Chromium reacts to, so churn no longer reaches the
browser. The check passes (exit 0, reason on stderr) only when such a rule is installed AND the
newest host veth (highest ifindex: the stack under test just created its own) shows
``disable_ipv6=1``. Anything else falls through to the churn check exactly as without the flag.
host-churn-guard.sh passes the flag by default (``OT_HOST_CHURN_CAUSE_CHECK=0`` turns it off): two
smoke runs under a container start/stop every 10 s showed zero ``ERR_NETWORK_CHANGED`` with the
rule active (measurement M-2, 2026-12-19).
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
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
    if args.cause_check:
        absent, reason = churn_cause_absent(RULES_DIR, NET_DIR, IPV6_CONF_DIR)
        if absent:
            print(f'host churn cannot reach the browser: {reason}', file=sys.stderr)
            return 0
        print(f'cause check did not pass ({reason}); checking for churn', file=sys.stderr)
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
