"""``ot-paper-aux/v1``: the facts of a session whose result is a tool's own report, not a per-file run.

The live latency run, the stepped load run, the playback load test, the cold-start rounds, the
determinism check and the component benchmarks each end in a report of their own (an
``ot-live-latency/v1`` file, an ``ot-load-report/v1`` file, a JSON from ``playback-load-test.py``, ...).
This record is what makes those reports readable later: the system and commit, the identity of the card
and the host, the preflight verdict, the exact commands, their exit codes, and the digest of every
output. Only reports that hold aggregates are copied beside it into git; raw logs (which carry
transcript text) stay in the git-ignored raw directory and appear here as a path and a digest.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from paper_bench.schema import GpuInfo, Preflight, SystemInfo

AUX_SCHEMA = 'ot-paper-aux/v1'


class _Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', populate_by_name=True)


class Command(_Strict):
    """One command of the session: what ran (secrets are paths, never values) and how it ended."""

    name: str
    argv: list[str]
    exit_code: int | None = None


class Output(_Strict):
    """One output file: where it is, its digest, and whether a copy is committed."""

    name: str
    path: str
    sha256: str | None
    committed: str | None = None


class AuxDoc(_Strict):
    """One session of a tool leg."""

    schema_: Literal['ot-paper-aux/v1'] = Field(alias='schema')
    leg: str
    window_id: str
    system: SystemInfo
    identity: dict[str, Any]
    gpu: GpuInfo
    preflight: Preflight | None = None
    start_utc: str
    end_utc: str
    commands: list[Command] = Field(min_length=1)
    outputs: list[Output] = Field(default_factory=list)
    telemetry: dict[str, Any] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


class AuxError(ValueError):
    """A record that does not satisfy ``ot-paper-aux/v1``."""


def digest(path: Path) -> str | None:
    """sha256 of a file, ``None`` when it does not exist (a failed tool leaves no output)."""
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def output(name: str, path: Path, docs_dir: Path | None = None) -> dict[str, Any]:
    """An output entry; with ``docs_dir`` the file is also copied there (aggregate reports only)."""
    committed = None
    if docs_dir is not None and path.is_file():
        docs_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, docs_dir / path.name)
        committed = str(docs_dir / path.name)
    return {'name': name, 'path': str(path), 'sha256': digest(path), 'committed': committed}


def write_aux(path: Path, doc: dict[str, Any]) -> AuxDoc:
    """Validate, then write canonical JSON; nothing partial on error."""
    try:
        record = AuxDoc.model_validate(doc)
    except ValidationError as exc:
        raise AuxError(f'{path}: {exc}') from exc
    if not record.identity.get('commit') or not record.identity.get('gpu'):
        raise AuxError(f'{path}: identity needs the commit and the gpu block')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(record.model_dump(by_alias=True), indent=2, sort_keys=True) + '\n',
        encoding='utf-8',
    )
    return record
