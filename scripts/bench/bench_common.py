"""Settings both benchmark packages (bench_parallel, e2e_bench) derive from the environment."""

from __future__ import annotations

import os
import string
import sys
from pathlib import Path
from types import ModuleType
from urllib.parse import quote, urlsplit, urlunsplit

REPO_ENV_FILE = Path(__file__).resolve().parent.parent.parent / '.env'


def sql_literal(value: object) -> str:
    """One SQL literal: an int as-is, a string single-quoted, a list/tuple comma-joined."""
    if isinstance(value, bool):
        raise TypeError('booleans are not SQL literals here')
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (list, tuple)):
        return ','.join(sql_literal(v) for v in value)
    return "'" + str(value).replace("'", "''") + "'"


def sql_fill(template: str, **values: object) -> str:
    """Fill ``${name}`` in a complete SQL statement, quoting every value as a literal.

    The statement text stays a fixed literal in the caller; values only ever arrive as quoted
    literals or integers, never as raw SQL.
    """
    return string.Template(template).substitute({k: sql_literal(v) for k, v in values.items()})


def _stack_target() -> ModuleType:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'lib'))
    import stack_target

    return stack_target


def backend_url() -> str:
    """BENCHMARK_BACKEND_URL, else the backend port the resolved stack publishes ('' if none)."""
    explicit = os.environ.get('BENCHMARK_BACKEND_URL', '')
    if explicit:
        return explicit
    port = _stack_target().observed_port('BACKEND_PORT')
    return f'http://localhost:{port}' if port else ''


def postgres_container() -> str:
    """BENCHMARK_DB_CONTAINER, else the resolved stack's running postgres ('' if none)."""
    return os.environ.get('BENCHMARK_DB_CONTAINER') or _stack_target().observed_container(
        'postgres'
    )


def _env_redis_password(env_file: Path) -> str:
    """REDIS_PASSWORD from the repo .env ('' when the file or the line is absent)."""
    try:
        with env_file.open() as f:
            for line in f:
                line = line.strip()
                if line.startswith('REDIS_PASSWORD='):
                    return line.split('=', 1)[1].split('#', 1)[0].strip().strip('"\'')
    except OSError:
        pass
    return ''


def _with_password(url: str, password: str) -> str:
    """Add *password* to a redis URL that names none; a URL with credentials is left alone."""
    parts = urlsplit(url)
    if not password or parts.password is not None or '@' in parts.netloc:
        return url
    return urlunsplit(parts._replace(netloc=f':{quote(password, safe="")}@{parts.netloc}'))


def load_redis_url(env_file: Path | None = None) -> str:
    """Build the Redis URL: BENCHMARK_REDIS_URL, else .env's password and the resolved stack's port.

    The stack's Redis requires a password, so a BENCHMARK_REDIS_URL that names a host and port but
    no credentials gets .env's REDIS_PASSWORD, the same one the port-resolved URL uses; without it
    the connection's HELLO is refused.

    Raises:
        SystemExit: Neither is set and no stack publishes a Redis port.
    """
    password = _env_redis_password(REPO_ENV_FILE if env_file is None else env_file)
    explicit = os.environ.get('BENCHMARK_REDIS_URL', '')
    if explicit:
        return _with_password(explicit, password)
    # The port is the stack's PUBLISHED one (an exported REDIS_PORT, else the resolved project),
    # never the .env value: a --fresh stack publishes at an offset the .env does not know.
    port = _stack_target().observed_port('REDIS_PORT')
    if not port:
        # Same refusal as cleanup-test-data's resolver: never a URL with no port, and never
        # the live stack's stock port guessed in its place.
        raise SystemExit(
            'stack-target: no REDIS_PORT resolved '
            '(export BENCHMARK_REDIS_URL or REDIS_PORT, or start a stack)'
        )
    return _with_password(f'redis://localhost:{port}/0', password)
