"""Settings the paper driver changes on a stack through the application's own admin API.

``engine.forced_alignment_languages`` is a DB-backed setting (``backend/app/api/endpoints/
engine_settings.py``): ``POST /api/admin/engine-settings/update`` stores it, ``DELETE
/api/admin/engine-settings/forced_alignment_languages`` reverts it to the default (off). It is the
same route the admin Engine panel and ``benchmark_parallel.py`` (``engine_families``) use, so no
database is edited. The stack is addressed through ``COMPOSE_PROJECT_NAME`` like the other tools.
"""

from __future__ import annotations

import requests

SETTING = 'forced_alignment_languages'
_TIMEOUT_S = 30
EXIT_UNREACHABLE = 4


class AdminError(RuntimeError):
    """The stack refused the setting or could not be reached."""


def _call(method: str, path: str, body: dict[str, str] | None = None) -> requests.Response:
    from bench_parallel import backend_api  # resolves the stack from COMPOSE_PROJECT_NAME at import

    url = backend_api.BACKEND_URL
    try:
        headers = {'Authorization': f'Bearer {backend_api.get_valid_token()}'}
        resp = requests.request(
            method, f'{url}{path}', headers=headers, json=body, timeout=_TIMEOUT_S
        )
    except (requests.RequestException, RuntimeError) as exc:
        raise AdminError(f'{url or "the stack"} is not reachable: {exc}') from exc
    if resp.status_code >= 400:
        raise AdminError(f'{method} {path}: {resp.status_code} {resp.text[:200]}')
    return resp


def set_forced_alignment(languages: list[str]) -> str:
    """Turn CTC forced alignment on for ``languages``; returns the stored value."""
    resp = _call('POST', '/api/admin/engine-settings/update', {SETTING: ','.join(languages)})
    stored: dict[str, object] = resp.json()
    return str(stored.get(SETTING))


def reset_forced_alignment() -> None:
    """Revert the setting to its default (off)."""
    _call('DELETE', f'/api/admin/engine-settings/{SETTING}')


def api_url() -> str:
    """The backend URL of the stack ``COMPOSE_PROJECT_NAME`` names (the port it publishes)."""
    from bench_parallel import backend_api

    if not backend_api.BACKEND_URL:
        raise AdminError('the stack publishes no backend port')
    return str(backend_api.BACKEND_URL)
