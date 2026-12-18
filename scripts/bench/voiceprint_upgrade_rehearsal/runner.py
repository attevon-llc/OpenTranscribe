"""Subprocess and HTTP front door shared by every subcommand, with one dry-run switch.

In dry-run nothing executes: each command or request is printed exactly as it would run and the
call returns an empty result, so a dry run is the review of what a real run does.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


class Runner:
    """Runs or, in dry-run mode, only prints the commands and requests of a rehearsal."""

    def __init__(self, *, dry_run: bool, repo: Path) -> None:
        """Create the runner for a repository checkout."""
        self.dry_run = dry_run
        self.repo = repo

    def note(self, message: str) -> None:
        """Print ``message`` as a comment line."""
        print(f'# {message}', flush=True)

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        stdin: str | None = None,
        capture: bool = False,
    ) -> str:
        """Run ``argv`` (or only print it when dry-running) and return its stdout if captured."""
        where = cwd or self.repo
        extra = ''.join(
            f'{k}={"<secret>" if k.startswith("MC_HOST_") else shlex.quote(v)} '
            for k, v in (env or {}).items()
        )
        print(f'+ (cd {where} && {extra}{shlex.join(argv)})', flush=True)
        if self.dry_run:
            return ''
        done = subprocess.run(
            list(argv),
            cwd=where,
            env={**os.environ, **(env or {})},
            input=stdin,
            text=True,
            capture_output=capture,
            check=False,
        )
        if done.returncode != 0:
            if capture and done.stderr:
                print(done.stderr, file=sys.stderr)
            raise SystemExit(f'command failed ({done.returncode}): {shlex.join(argv)}')
        return done.stdout if capture else ''

    def http(
        self,
        method: str,
        url: str,
        *,
        token: str,
        json_body: Mapping[str, Any] | None = None,
        timeout: float = 60.0,
    ) -> Any:
        """Send an authenticated HTTP request, or only print it when dry-running."""
        print(f'+ {method} {url}' + (f' {json_body}' if json_body else ''), flush=True)
        if self.dry_run:
            return {}
        import requests

        resp = requests.request(
            method,
            url,
            json=json_body,
            headers={'Authorization': f'Bearer {token}'},
            timeout=timeout,
        )
        resp.raise_for_status()
        if 'text/csv' in resp.headers.get('content-type', ''):
            return resp.text
        return resp.json() if resp.content else {}
