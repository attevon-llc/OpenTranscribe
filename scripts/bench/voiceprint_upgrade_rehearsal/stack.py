"""Addressing one `--fresh` deployment: container names, ports, and read-only queries into it.

Names follow opentr.sh: project `otfresh-<slug>`, containers `otfresh-<slug>-<service>`
(FRESH_NAMED_SERVICES in opentr.sh). Credentials are never read from `.env`: Postgres is
reached through the container's own environment, the API through REHEARSAL_TOKEN or
REHEARSAL_EMAIL / REHEARSAL_PASSWORD from the caller's shell.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .runner import Runner

DEFAULT_BACKEND_PORT = 5174
_PSQL = 'psql -X -q -At -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-opentranscribe}" -c "$1"'


def slug(name: str) -> str:
    """Same sanitising as opentr.sh `fresh_sanitize_name`."""
    return re.sub(r'^-|-$', '', re.sub(r'[^a-z0-9]+', '-', name.lower())) or 'default'


@dataclass(frozen=True)
class Stack:
    """A fresh rehearsal stack, addressed by name and checkout."""

    name: str
    repo: Path

    @property
    def project(self) -> str:
        """Return the compose project name."""
        return f'otfresh-{slug(self.name)}'

    def container(self, service: str) -> str:
        """Return the container name of ``service``."""
        return f'{self.project}-{service}'

    def port_offset(self) -> int:
        # state lives in the checkout that started the stack: this one, or a tag worktree before `upgrade`
        """Return the stack's port offset, or 0 when none was recorded."""
        for root in (self.repo, *sorted((self.repo / '.claude' / 'worktrees').glob('rehearsal-*'))):
            f = root / '.fresh' / f'{self.name}.offset'
            if f.is_file():
                return int(f.read_text().strip())
        return 0

    def api_url(self) -> str:
        """Return the backend API base URL."""
        return (
            os.environ.get('REHEARSAL_API_URL')
            or f'http://localhost:{DEFAULT_BACKEND_PORT + self.port_offset()}'
        )

    def token(self) -> str:
        """Return an API bearer token from the environment or by logging in."""
        tok = os.environ.get('REHEARSAL_TOKEN')
        if tok:
            return tok
        email, password = os.environ.get('REHEARSAL_EMAIL'), os.environ.get('REHEARSAL_PASSWORD')
        if not (email and password):
            raise SystemExit(
                'set REHEARSAL_TOKEN, or REHEARSAL_EMAIL and REHEARSAL_PASSWORD (a super_admin)'
            )
        import requests

        resp = requests.post(
            f'{self.api_url()}/api/auth/token',
            data={'username': email, 'password': password},
            timeout=30,
        )
        resp.raise_for_status()
        return str(resp.json()['access_token'])

    def api(self, rn: Runner, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        """Call the backend API with this stack's token."""
        token = '' if rn.dry_run else self.token()
        return rn.http(method, f'{self.api_url()}{path}', token=token, json_body=body)

    def psql(self, rn: Runner, sql: str) -> str:
        """Run ``sql`` in the stack's Postgres and return its trimmed output."""
        argv = ['docker', 'exec', self.container('postgres'), 'sh', '-c', _PSQL, 'sh', sql]
        return rn.run(argv, capture=True).strip()

    def psql_json(self, rn: Runner, sql: str) -> Any:
        """Run ``sql`` in Postgres and parse its output as JSON, or ``None`` when empty."""
        out = self.psql(rn, sql)
        return json.loads(out) if out else None

    def opensearch(
        self,
        rn: Runner,
        path: str,
        *,
        container: str | None = None,
        data: str | None = None,
        method: str = 'GET',
    ) -> Any:
        """Curl inside the OpenSearch container (security plugin is disabled in this stack)."""
        argv = [
            'docker',
            'exec',
            '-i',
            container or self.container('opensearch'),
            'curl',
            '-sS',
            '-X',
            method,
            '-H',
            'Content-Type: application/json',
        ]
        if data is not None:
            argv += ['--data-binary', '@-']
        argv.append(f'http://localhost:9200/{path}')
        out = rn.run(argv, stdin=data, capture=True)
        return json.loads(out) if out.strip() else {}

    def scroll(
        self,
        rn: Runner,
        index: str,
        fields: list[str] | None = None,
        *,
        container: str | None = None,
        page_size: int = 500,
    ) -> list[dict[str, Any]]:
        """Every hit of an index (`_id`, `_source`) through the scroll API; read only."""
        query: dict[str, Any] = {'size': page_size, 'query': {'match_all': {}}}
        if fields is not None:
            query['_source'] = fields
        page = self.opensearch(
            rn,
            f'{index}/_search?scroll=2m',
            container=container,
            data=json.dumps(query),
            method='POST',
        )
        hits: list[dict[str, Any]] = []
        while page.get('hits', {}).get('hits'):
            hits += page['hits']['hits']
            page = self.opensearch(
                rn,
                '_search/scroll',
                container=container,
                method='POST',
                data=json.dumps({'scroll': '2m', 'scroll_id': page['_scroll_id']}),
            )
        return hits

    def bulk_index(
        self,
        rn: Runner,
        index: str,
        docs: list[tuple[str, dict[str, Any]]],
        *,
        container: str | None = None,
        chunk: int = 500,
    ) -> None:
        """Bulk-index ``(id, document)`` pairs into ``index`` in chunks."""
        for i in range(0, len(docs), chunk):
            lines = []
            for doc_id, source in docs[i : i + chunk]:
                lines += [
                    json.dumps({'index': {'_index': index, '_id': doc_id}}),
                    json.dumps(source),
                ]
            res = self.opensearch(
                rn, '_bulk', container=container, data='\n'.join(lines) + '\n', method='POST'
            )
            if res.get('errors'):
                raise SystemExit(f'bulk index into {index} reported errors')
