"""The stack's HTTP API and database, as a user and an operator reach them."""

from __future__ import annotations

import csv
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import requests

from .target import AppTarget

DEFAULT_EMAIL = (
    'admin@example.com'  # the documented dev admin (scripts/CLAUDE.md), never a real account
)


def credentials() -> tuple[str, str]:
    """E2E_ADMIN_EMAIL / E2E_ADMIN_PASSWORD, else the dev stack's documented admin."""
    return (
        os.environ.get('E2E_ADMIN_EMAIL', DEFAULT_EMAIL),
        os.environ.get('E2E_ADMIN_PASSWORD', 'password'),
    )


def login(target: AppTarget) -> tuple[str, str]:
    """(access token, CSRF token) for the dev admin."""
    email, secret = credentials()
    session = requests.Session()
    resp = session.post(
        f'{target.api_url}/api/auth/login',
        data={'username': email, 'password': secret},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()['access_token'], session.cookies.get('csrf_token') or ''


def cookie_header(token: str, csrf: str) -> str:
    """The cookie line ``ot-live-sim --cookie-file`` reads."""
    return f'access_token={token}; csrf_token={csrf}'


def write_cookie_file(target: AppTarget, path: Path) -> None:
    """Log in and write the cookie file (mode 0600)."""
    token, csrf = login(target)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as fh:
        fh.write(cookie_header(token, csrf))


def manifest_rows(root: Path) -> list[dict[str, str]]:
    """Every row of the dataset root's ``MANIFEST.tsv`` (dataset, split, meeting_id, audio_path)."""
    with (root / 'MANIFEST.tsv').open(encoding='utf-8', newline='') as fh:
        return list(csv.DictReader(fh, delimiter='\t'))


def upload_one(
    target: AppTarget, token: str, path: Path, name: str, model: str | None, prepare: bool = True
) -> tuple[str, dict[str, Any]]:
    """Upload one file; returns (file uuid, status info).

    ``prepare`` (the UI's own path) reserves the file first and names the per-file model;
    without it the file is posted directly (the batch background path the T15 runs used) and
    no file uuid is returned: read such uploads back by name (``uploaded_rows``).
    """
    headers = {'Authorization': f'Bearer {token}'}
    fid = ''
    if prepare:
        body: dict[str, Any] = {
            'filename': name,
            'file_size': path.stat().st_size,
            'content_type': 'audio/wav',
        }
        if model:
            body['whisper_model'] = model
        r = requests.post(
            f'{target.api_url}/api/files/prepare', headers=headers, json=body, timeout=60
        )
        if r.status_code >= 300:
            return '', {'prepare_status': r.status_code, 'prepare_body': r.text[:500]}
        fid = r.json()['file_id']
        headers = {**headers, 'X-File-ID': fid}
    with path.open('rb') as fh:
        u = requests.post(
            f'{target.api_url}/api/files',
            headers=headers,
            files={'file': (name, fh, 'audio/wav')},
            timeout=900,
        )
    return fid, {
        'upload_status': u.status_code,
        'upload_body': u.text[:300] if u.status_code >= 300 else '',
    }


def stage_timings(target: AppTarget, token: str, fid: str) -> list[dict[str, Any]]:
    """The API's stage timing rows of a file."""
    r = requests.get(
        f'{target.api_url}/api/files/{fid}/stage-timings',
        headers={'Authorization': f'Bearer {token}'},
        timeout=30,
    )
    r.raise_for_status()
    records: list[dict[str, Any]] = r.json().get('records', [])
    return records


def psql(target: AppTarget, sql: str, **variables: str) -> list[list[str]]:
    """Run SQL in the stack's Postgres; values go in as psql variables (``:'name'``), never text."""
    argv = [
        'docker',
        'exec',
        '-i',
        target.postgres_container,
        'psql',
        '-U',
        'postgres',
        '-d',
        'opentranscribe',
        '-At',
        '-F',
        '\t',
        '-f',
        '-',
    ]
    for key, value in variables.items():
        argv += ['-v', f'{key}={value}']
    out = subprocess.run(
        argv, input=sql, check=True, capture_output=True, text=True, timeout=60
    ).stdout
    return [line.split('\t') for line in out.splitlines() if line]


FILE_COLUMNS = (
    'status',
    'duration',
    'upload_time',
    'task_started_at',
    'completed_at',
    'whisper_model',
    'requested_whisper_model',
    'asr_model',
    'id',
)


def file_row(target: AppTarget, fid: str) -> dict[str, str]:
    """The processing columns of one file by its uuid ({} when it is not there)."""
    rows = psql(
        target,
        'SELECT status, duration, upload_time, task_started_at, completed_at, whisper_model, '
        "requested_whisper_model, asr_model, id FROM media_file WHERE uuid = :'fid'",
        fid=fid,
    )
    return dict(zip(FILE_COLUMNS, rows[0], strict=False)) if rows else {}


def segments(target: AppTarget, media_file_id: str) -> list[list[str]]:
    """Stored segments of a file: words json, start, end, text."""
    return psql(
        target,
        "SELECT COALESCE(words::text,'null'), start_time, end_time, text FROM transcript_segment "
        'WHERE media_file_id = :mid ORDER BY start_time',
        mid=str(int(media_file_id)),
    )


def uploaded_rows(target: AppTarget, pattern: str) -> Sequence[list[str]]:
    """Processing rows of files whose name matches the LIKE ``pattern``, oldest upload first."""
    return psql(
        target,
        'SELECT filename, duration, upload_time, task_started_at, completed_at, status '
        "FROM media_file WHERE filename LIKE :'pat' ORDER BY upload_time",
        pat=pattern,
    )
