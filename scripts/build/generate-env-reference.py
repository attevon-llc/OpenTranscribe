#!/usr/bin/env python3
"""Generate the environment variable reference from the code (plan 04 ENV-3).

One source, one generator, no hand-kept list. It reads:

* the settings classes (``app.core.config.Settings.model_fields``): name, coded default,
  description;
* the settings registry (``app.services.system.settings_registry.REGISTRY``): the names an
  admin edits in the UI, and their page;
* the shipped compose files (``docker-compose.yml``, ``deploy/compose/**/*.yml``): every
  ``${NAME}`` they interpolate, and its ``:-default``;
* ``.env.example``: the basic tier (the names a new install sets).

and writes two files:

* the table block of ``docs-site/docs/configuration/environment-variables.md`` (between the
  ``BEGIN GENERATED`` and ``END GENERATED`` comments; the prose around it is kept);
* ``scripts/lib/admin-editable-env.txt``, the list ``opentranscribe.sh update-full`` reads to
  tell a user which ``.env`` lines the admin UI now edits.

The settings classes are imported in a child process with a scrubbed environment and a
temporary working directory, so neither the caller's shell nor a ``.env`` file can change a
default (``Settings`` reads ``env_file`` relative to the working directory).

Usage::

    backend/venv/bin/python scripts/build/generate-env-reference.py          # write
    backend/venv/bin/python scripts/build/generate-env-reference.py --check  # exit 1 on drift
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / 'backend'
PAGE = REPO / 'docs-site/docs/configuration/environment-variables.md'
ADMIN_LIST = REPO / 'scripts/lib/admin-editable-env.txt'
ENV_EXAMPLE = REPO / '.env.example'
BEGIN = '{/*BEGIN GENERATED: scripts/build/generate-env-reference.py; do not edit by hand*/}'
END = '{/*END GENERATED*/}'
MARKER = '{/*GENERATED*/}'

_INTERP_BODY = re.compile(r'([A-Z][A-Z0-9_]*)(?:(:?[-?])(.*))?$', re.S)
_ENV_LINE = re.compile(r'^#?\s?([A-Z][A-Z0-9_]*)=')
_PY_READ = re.compile(
    r'\b(?:env_int|env_float|env_bool|env_str|env_raw|env_is_set|getenv|environ\.get|env\.get)\(\s*'
    r"[\"']([A-Z][A-Z0-9_]*)[\"'](?:\s*,\s*([^,)\n]+))?"
)
_LITERAL = re.compile(r"^(?:-?\d+(?:\.\d+)?|True|False|\"[^\"]*\"|'[^']*')$")
_PY_ENV_CONST = re.compile(r"(?:\b[A-Z_]*_ENV\s*=\s*|environ\[\s*)[\"']([A-Z][A-Z0-9_]*)[\"']")
_SHELL_READ = re.compile(
    r"(?:\b(?:read_env_value|_upsert_env|env_value|env_or_dotenv)\s+[\"']?|\bval\([\"'])"
    r'([A-Z][A-Z0-9_]*)'
)
# The dev launcher's overlay libraries read their settings as ${NAME:-default}.
_LAUNCHER_READ = re.compile(r'\$\{([A-Z][A-Z0-9]*_[A-Z0-9_]*[A-Z0-9]):-')
_LAUNCHER_FILES = ('scripts/lib/*-overlay.sh', 'scripts/lib/engine-scale.sh')
_VITE_READ = re.compile(r'import\.meta\.env\.([A-Z][A-Z0-9_]*)')
# Names a third-party SDK reads itself, so no line of ours shows them. Keep this to SDK-defined
# names the deployment documents (OBS-2/OBS-4); the reader column links the spec.
_OTEL_SPEC = 'https://opentelemetry.io/docs/specs/otel/configuration/sdk-environment-variables/'
_OTLP_SPEC = 'https://opentelemetry.io/docs/specs/otel/protocol/exporter/'
_OTEL_PY = 'https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/fastapi/fastapi.html'
SDK_READS: dict[str, tuple[str, str]] = {
    'OTEL_EXPORTER_OTLP_ENDPOINT': ('OpenTelemetry SDK', _OTLP_SPEC),
    'OTEL_EXPORTER_OTLP_PROTOCOL': ('OpenTelemetry SDK', _OTLP_SPEC),
    'OTEL_EXPORTER_OTLP_HEADERS': ('OpenTelemetry SDK', _OTLP_SPEC),
    'OTEL_RESOURCE_ATTRIBUTES': ('OpenTelemetry SDK', _OTEL_SPEC),
    'OTEL_TRACES_SAMPLER': ('OpenTelemetry SDK', _OTEL_SPEC),
    'OTEL_TRACES_SAMPLER_ARG': ('OpenTelemetry SDK', _OTEL_SPEC),
    'OTEL_BSP_MAX_QUEUE_SIZE': ('OpenTelemetry SDK', _OTEL_SPEC),
    'OTEL_BSP_SCHEDULE_DELAY': ('OpenTelemetry SDK', _OTEL_SPEC),
    'OTEL_PYTHON_FASTAPI_EXCLUDED_URLS': ('OpenTelemetry FastAPI instrumentation', _OTEL_PY),
}
_SHELL_FILES = ('opentranscribe.sh', 'setup-opentranscribe.sh', 'opentr.sh')


def compose_files() -> list[Path]:
    """The shipped compose files, in a stable order."""
    files = [REPO / 'docker-compose.yml']
    files += sorted((REPO / 'deploy/compose').rglob('*.yml'))
    return [f for f in files if f.is_file()]


def _interpolations(line: str) -> list[tuple[str, str | None]]:
    """Every ``${NAME...}`` of a line, nested ones too, with its ``-``/``:-`` default."""
    found: list[tuple[str, str | None]] = []
    start = line.find('${')
    while start != -1:
        depth, end = 0, start
        while end < len(line):
            if line.startswith('${', end):
                depth += 1
                end += 2
                continue
            if line[end] == '}':
                depth -= 1
                if depth == 0:
                    break
            end += 1
        match = _INTERP_BODY.match(line[start + 2 : end])
        if match:
            name, op, default = match.groups()
            found.append((name, default if op in (':-', '-') else None))
        start = line.find('${', start + 2)
    return found


# Set by the invoking shell, never by an operator (PWD is the per-tree default of
# ENGINE_TARGET_CACHE_ID): not deployment variables.
_SHELL_PROVIDED = frozenset({'PWD', 'HOME', 'USER'})


def compose_names() -> dict[str, str | None]:
    """Every interpolated name and its first default (``None`` when it has none)."""
    found: dict[str, str | None] = {}
    for path in compose_files():
        for line in path.read_text(encoding='utf-8').splitlines():
            if line.lstrip().startswith('#'):
                continue
            for name, default in _interpolations(line):
                if name in _SHELL_PROVIDED:
                    continue
                if found.get(name) is None:
                    found[name] = default
    return found


def backend_env_reads() -> dict[str, str | None]:
    """Names ``backend/app`` reads straight from the environment, with a literal default.

    A default is shown only when every code read of the name passes the same literal; prose
    (comments, and docstring lines quoting a call in double backticks) is not a read.
    """
    found: dict[str, set[str | None]] = {}
    for path in sorted((BACKEND / 'app').rglob('*.py')):
        text = path.read_text(encoding='utf-8')
        for name in _PY_ENV_CONST.findall(text):
            found.setdefault(name, set())
        for line in text.splitlines():
            if line.lstrip().startswith('#') or '``' in line:
                continue
            for name, arg in _PY_READ.findall(line):
                arg = arg.strip()
                found.setdefault(name, set()).add(arg.strip('"\'') if _LITERAL.match(arg) else None)
    return {n: next(iter(v)) if len(v) == 1 else None for n, v in found.items()}


def shell_text() -> str:
    """The manager, installer and their libraries, for the "scripts" reader column."""
    paths = (
        [REPO / f for f in _SHELL_FILES]
        + sorted((REPO / 'scripts/lib').glob('*.sh'))
        + sorted((REPO / 'scripts/ops').glob('*.sh'))
    )
    return '\n'.join(p.read_text(encoding='utf-8') for p in paths if p.is_file())


def launcher_reads() -> set[str]:
    """Names the dev launcher's overlay libraries read with a default (``*_FLAG`` excluded)."""
    names: set[str] = set()
    assigned: set[str] = set()
    for pattern in _LAUNCHER_FILES:
        for path in sorted(REPO.glob(pattern)):
            text = path.read_text(encoding='utf-8')
            names.update(_LAUNCHER_READ.findall(text))
            assigned.update(re.findall(r'^\s*(?:local |export )?([A-Z][A-Z0-9_]*)=', text, re.M))
    return {n for n in names - assigned if not n.endswith('_FLAG')}


def frontend_reads() -> set[str]:
    """``import.meta.env`` names the frontend source reads (tests excluded)."""
    names: set[str] = set()
    for path in sorted((REPO / 'frontend/src').rglob('*.ts')) + sorted(
        (REPO / 'frontend/src').rglob('*.svelte')
    ):
        if '.test.' not in path.name:
            names.update(_VITE_READ.findall(path.read_text(encoding='utf-8')))
    return names - {'MODE', 'DEV', 'PROD', 'SSR', 'BASE_URL'}


def env_example_names() -> list[str]:
    """The names ``.env.example`` sets or shows commented, in file order."""
    names: list[str] = []
    for line in ENV_EXAMPLE.read_text(encoding='utf-8').splitlines():
        m = _ENV_LINE.match(line)
        if m and m.group(1) not in names:
            names.append(m.group(1))
    return names


def _child() -> None:
    """Print the settings fields and the registry as JSON (runs in the scrubbed child)."""
    sys.path.insert(0, str(BACKEND))
    import importlib

    from pydantic_settings import BaseSettings

    from app.services.system.settings_registry import REGISTRY

    for path in sorted((BACKEND / 'app/core').rglob('*.py')):
        if '(BaseSettings)' in path.read_text(encoding='utf-8'):
            rel = path.relative_to(BACKEND).with_suffix('')
            importlib.import_module('.'.join(rel.parts))
    classes: list[type[BaseSettings]] = []
    pending = list(BaseSettings.__subclasses__())
    while pending:
        cls = pending.pop()
        if cls.__module__.startswith('app.') and cls not in classes:
            classes.append(cls)
            pending.extend(cls.__subclasses__())
    all_fields = {}
    for cls in sorted(classes, key=lambda c: (c.__module__, c.__qualname__)):
        all_fields.update(cls.model_fields)

    fields = {}
    for name, field in sorted(all_fields.items()):
        default = field.get_default(call_default_factory=True)
        fields[name] = {
            'default': None if default is None else str(default),
            'description': (field.description or '').strip(),
        }
    registry = {name: spec.page for name, spec in REGISTRY.items()}
    print(json.dumps({'fields': fields, 'registry': registry}))


def load_code() -> dict:
    """Run :func:`_child` with an environment that holds no deployment value."""
    with tempfile.TemporaryDirectory(prefix='ot-envref.') as tmp:
        env = {
            'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
            'HOME': tmp,
            'TEMP_DIR': tmp,
            'DATA_DIR': tmp,
            'MODELS_DIR': tmp,
            'TESTING': 'True',
        }
        out = subprocess.run(
            [sys.executable, '-I', str(Path(__file__).resolve()), '--child'],
            cwd=tmp,
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=120,
        )
    data: dict = json.loads(out.stdout.strip().splitlines()[-1])
    for field in data['fields'].values():
        if field['default'] and tmp in field['default']:
            field['default'] = None
    return data


def _cell(value: str | None) -> str:
    """A table cell: the value as inline code, or empty."""
    if value is None or value == '':
        return ''
    value = value.replace('|', '\\|').replace('`', "'")
    return f'`{value}`'


def build_rows() -> tuple[list[tuple[str, str, str, str, str]], list[tuple[str, str]]]:
    """Every name as (name, tier, default, readers, admin page), and the admin list."""
    code = load_code()
    fields: dict = code['fields']
    registry: dict[str, str] = code['registry']
    compose = compose_names()
    direct = backend_env_reads()
    shell = shell_text()
    shell_names = set(_SHELL_READ.findall(shell)) | launcher_reads()
    vite = frontend_reads()
    basic = set(env_example_names())
    names = sorted(
        set(fields)
        | set(registry)
        | set(compose)
        | set(direct)
        | basic
        | shell_names
        | vite
        | set(SDK_READS)
    )
    rows = []
    for name in names:
        tier = 'basic' if name in basic else 'admin' if name in registry else 'advanced'
        readers = []
        if name in fields or name in direct:
            readers.append('backend')
        if name in compose:
            readers.append('compose')
        if name in vite:
            readers.append('frontend')
        if name in SDK_READS:
            label, url = SDK_READS[name]
            readers.append(f'[{label}]({url})')
        if name in shell_names or re.search(r'\$\{?' + name + r'\b', shell):
            readers.append('scripts')
        # What a deployment gets: a compose `:-default` reaches the container before the code
        # default can apply.
        if compose.get(name):
            default = compose[name]
        elif name in fields:
            default = fields[name]['default']
        else:
            default = direct.get(name)
        rows.append(
            (name, tier, _cell(default), ', '.join(readers) or 'none found', registry.get(name, ''))
        )
    admin = sorted(registry.items())
    return rows, admin


def render_block(rows: list[tuple[str, str, str, str, str]]) -> str:
    """The generated block: one table per tier."""
    titles = {
        'basic': ('Basic: in `.env.example`', 'Set these at install. The installer writes them.'),
        'admin': (
            'Admin: edited in the UI',
            'Set in the admin settings page named in each row. A value in `.env` is still honoured until an admin saves one '
            '(the database, then `.env`, then the default).',
        ),
        'advanced': (
            'Advanced: `.env` only',
            'Read when a container starts or before the database is up. Add a line to `.env` only '
            'to change the default.',
        ),
    }
    out = [BEGIN, '', '## Reference: every variable', '']
    out.append(
        f"{len(rows)} names, generated from the settings classes, the settings registry, the backend's direct "
        'environment reads and the compose files.'
    )
    for tier in ('basic', 'admin', 'advanced'):
        title, intro = titles[tier]
        tier_rows = [r for r in rows if r[1] == tier]
        out += ['', f'### {title}', '', intro, '']
        if tier == 'admin':
            out += ['| Name | Default | Read by | Admin page |', '| --- | --- | --- | --- |']
            out += [f'| `{n}` | {d} | {rd} | `{p}` |' for n, _, d, rd, p in tier_rows]
        else:
            out += ['| Name | Default | Read by |', '| --- | --- | --- |']
            out += [f'| `{n}` | {d} | {rd} |' for n, _, d, rd, _ in tier_rows]
    out += ['', END]
    return '\n'.join(out)


def render_page(current: str, block: str) -> str:
    """Splice the block into the page, keeping the prose and the marker near the top."""
    lines = current.split('\n')
    if MARKER not in lines[:4]:
        end_fm = lines.index('---', 1) if lines and lines[0] == '---' else -1
        lines.insert(end_fm + 1, MARKER)
    text = '\n'.join(lines)
    if BEGIN in text:
        head, rest = text.split(BEGIN, 1)
        tail = rest.split(END, 1)[1]
        return head + block + tail
    anchor = '\n## Next Steps'
    if anchor in text:
        head, tail = text.split(anchor, 1)
        return head.rstrip('\n') + '\n\n' + block + '\n' + anchor + tail
    return text.rstrip('\n') + '\n\n' + block + '\n'


def render_admin_list(admin: list[tuple[str, str]]) -> str:
    """The manager's list: one ``name<TAB>page`` line per registry setting."""
    header = [
        '# Generated by scripts/build/generate-env-reference.py from the settings registry; do not edit.',
        '# name<TAB>admin page: .env names the admin UI edits (opentranscribe.sh update-full lists them).',
    ]
    return '\n'.join(header + [f'{n}\t{p}' for n, p in admin]) + '\n'


def main(argv: list[str] | None = None) -> int:
    """Write the generated files, or with ``--check`` report which are stale (exit 1)."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--check', action='store_true', help='exit 1 if a generated file is stale')
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.child:
        _child()
        return 0
    rows, admin = build_rows()
    targets = {
        PAGE: render_page(PAGE.read_text(encoding='utf-8'), render_block(rows)),
        ADMIN_LIST: render_admin_list(admin),
    }
    stale = [
        p for p, text in targets.items() if not p.is_file() or p.read_text(encoding='utf-8') != text
    ]
    if args.check:
        for path in stale:
            print(
                f'stale: {path.relative_to(REPO)}; run scripts/build/generate-env-reference.py',
                file=sys.stderr,
            )
        return 1 if stale else 0
    for path in stale:
        path.write_text(targets[path], encoding='utf-8')
        print(f'wrote {path.relative_to(REPO)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
