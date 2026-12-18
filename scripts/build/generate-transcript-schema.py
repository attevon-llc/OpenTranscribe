#!/usr/bin/env python3
"""Generate or verify the published JSON Schema of the transcript export (v0.10.0, plan 11.2).

Usage:
    backend/venv/bin/python scripts/build/generate-transcript-schema.py --write   # regenerate
    backend/venv/bin/python scripts/build/generate-transcript-schema.py --check   # verify (CI)

``docs-site/static/schemas/opentranscribe-transcript-v2.json`` is the document third parties
validate an ``opentranscribe.transcript`` version 2 export against. It is built from the Pydantic
model the exporter and the importer share (``app.schemas.transcript_export_v2``), so it cannot
drift from what the code writes: edit the model, then run ``--write``.

Like ``generate-openapi.py`` it imports ``app``, so it needs the backend venv and runs from
``backend/`` without reading the operator's ``.env``.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / 'backend'
SCHEMA_PATH = REPO_ROOT / 'docs-site' / 'static' / 'schemas' / 'opentranscribe-transcript-v2.json'


def _prepare_environment() -> None:
    """Make ``app`` importable without a stack and without the operator's ``.env``."""
    if 'app' in sys.modules:  # imported by a test session that already configured this
        return
    tmp = tempfile.gettempdir()
    for key in ('TEMP_DIR', 'DATA_DIR', 'MODELS_DIR'):
        os.environ.setdefault(key, tmp)
    os.environ.setdefault('TESTING', 'True')
    os.chdir(BACKEND_DIR)
    sys.path.insert(0, str(BACKEND_DIR))


def render() -> str:
    """The schema document as it is committed: sorted keys, UTF-8, trailing newline."""
    _prepare_environment()
    from app.schemas.transcript_export_v2 import published_json_schema

    return json.dumps(published_json_schema(), indent=2, sort_keys=True, ensure_ascii=False) + '\n'


def main(argv: list[str] | None = None) -> int:
    """Run ``--write`` or ``--check``; the exit status is the CI result."""
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--write', action='store_true', help='regenerate the committed schema')
    mode.add_argument('--check', action='store_true', help='fail if the committed schema is stale')
    args = parser.parse_args(argv)

    generated = render()
    if args.write:
        SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
        SCHEMA_PATH.write_text(generated, encoding='utf-8')
        print(f'wrote {SCHEMA_PATH}')
        return 0

    committed = SCHEMA_PATH.read_text(encoding='utf-8') if SCHEMA_PATH.is_file() else ''
    if committed == generated:
        return 0
    diff = difflib.unified_diff(
        committed.splitlines(), generated.splitlines(), 'committed', 'generated', lineterm=''
    )
    print('\n'.join(list(diff)[:200]), file=sys.stderr)
    print(
        'error: the published transcript schema is stale. Regenerate with: '
        'backend/venv/bin/python scripts/build/generate-transcript-schema.py --write',
        file=sys.stderr,
    )
    return 1


if __name__ == '__main__':
    sys.exit(main())
