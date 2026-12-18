"""``ot-paper-run/v1``: one file per pass, validated on write and on read (plan section 8).

Pydantic v2 models (docs: https://docs.pydantic.dev/latest/concepts/models/, ``extra='forbid'``
rejects a misspelt field instead of dropping it). A run without identity, without the ``emulated``
flag, or with a ``timed`` pass that has no preflight verdict does not validate, so a number is never
stored beside the facts that make it readable.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

RUN_SCHEMA = 'ot-paper-run/v1'
SYSTEM_IDS = ('A', 'B', 'B-fp16', 'C', 'C-pk')
#: Systems of the model ladder (``ladder_systems.py``) are generated, one per model, precision and
#: diarization mode, so their ids are a family rather than a list.
LADDER_ID = re.compile(r'^L-[A-Za-z0-9][A-Za-z0-9.\-]*$')
PASS_KINDS = ('accuracy', 'warmup', 'timed')


class _Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', populate_by_name=True)


class PassInfo(_Strict):
    """The pass this file records: index, kind, seed, order and UTC times."""

    index: int = Field(ge=0)
    kind: Literal['accuracy', 'warmup', 'timed']
    order_seed: int | None = None
    order: list[str] = Field(default_factory=list)
    #: Files dispatched together (1: one at a time) and the wall seconds of each batch of the pass.
    concurrency: int = Field(default=1, ge=1)
    batch_wall_s: list[float] = Field(default_factory=list)
    start_utc: str
    end_utc: str


class SystemInfo(_Strict):
    """The system under test: id, code commit, images and effective environment."""

    id: str
    code_commit: str = Field(min_length=7)
    freeze_tag: str | None = None
    images: dict[str, str] = Field(default_factory=dict)
    config_effective_sha256: str | None = None
    env_effective: dict[str, str] = Field(default_factory=dict)
    models: list[dict[str, Any]] = Field(default_factory=list)
    precision: dict[str, str] = Field(default_factory=dict)

    @field_validator('id')
    @classmethod
    def _known_system(cls, value: str) -> str:
        if value not in SYSTEM_IDS and not LADDER_ID.match(value):
            raise ValueError(f'unknown system id {value!r}')
        return value


class GpuInfo(_Strict):
    """The card used; ``emulated`` is required so a cap is never implicit."""

    index: int
    pci_bus_id: str
    budget_cap_mb: int | None = None
    emulated: bool


class Preflight(_Strict):
    """The pre-pass host checks and their verdict."""

    ok: bool
    load1: float | None = None
    gpu_temp_c: float | None = None
    foreign_gpu_processes: int | None = None
    problems: list[str] = Field(default_factory=list)


class FileRun(_Strict):
    """The measurements of one recording in one pass."""

    recording_id: str
    audio_sha256: str | None = None
    duration_s: float = Field(gt=0)
    status: Literal['completed', 'error', 'timeout', 'dispatch_failed']
    wall_s: float | None = Field(default=None, ge=0)
    rtf: float | None = None
    stage_s: dict[str, float] = Field(default_factory=dict)
    pipeline_timing_ms: dict[str, int] = Field(default_factory=dict)
    peak_vram_process_mib: int | None = None
    peak_vram_device_mib: int | None = None
    energy_j: float | None = None
    energy_incremental_j: float | None = None
    energy_method: str | None = None
    gpu_util_mean: float | None = None
    cpu_s: dict[str, float] = Field(default_factory=dict)
    rss_peak_mib: dict[str, float] = Field(default_factory=dict)
    throttle_flags: list[str] = Field(default_factory=list)
    load1_max: float | None = None
    result_sha256: str | None = None


class RawInfo(_Strict):
    """Where the raw outputs of the pass live and the digest of the sampler CSV."""

    dir: str
    sampler_csv_sha256: str | None = None


class RunDoc(_Strict):
    """One pass of one leg: ``ot-paper-run/v1``."""

    schema_: Literal['ot-paper-run/v1'] = Field(alias='schema')
    leg: str
    window_id: str
    pass_: PassInfo = Field(alias='pass')
    system: SystemInfo
    identity: dict[str, Any]
    gpu: GpuInfo
    preflight: Preflight | None = None
    files: list[FileRun] = Field(min_length=1)
    raw: RawInfo

    @model_validator(mode='after')
    def _facts_that_make_a_number_readable(self) -> RunDoc:
        if not self.identity.get('commit') or not self.identity.get('gpu'):
            raise ValueError(
                'identity needs the commit and the gpu block (bench_identity.run_identity)'
            )
        if self.pass_.kind == 'timed':
            if self.preflight is None:
                raise ValueError('a timed pass needs its preflight verdict')
            if self.pass_.order_seed is None or not self.pass_.order:
                raise ValueError('a timed pass records the seed and the order it ran in')
        return self


class ValidationError(ValueError):
    """A run file that does not satisfy ``ot-paper-run/v1``; the message names the file."""


def validate_run(doc: dict[str, Any], where: str = '<doc>') -> RunDoc:
    """Validate a run document; raises ``ValidationError`` naming ``where``."""
    from pydantic import ValidationError as PydanticError

    try:
        return RunDoc.model_validate(doc)
    except PydanticError as exc:
        raise ValidationError(f'{where}: {exc}') from exc


def write_run(path: Path, doc: dict[str, Any]) -> RunDoc:
    """Validate, then write canonical JSON (sorted keys, 2-space indent); nothing partial on error."""
    run = validate_run(doc, str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(run.model_dump(by_alias=True), indent=2, sort_keys=True) + '\n', encoding='utf-8'
    )
    return run


def load_run(path: Path) -> RunDoc:
    """Read and validate a run file."""
    try:
        doc = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError(f'{path}: {exc}') from exc
    return validate_run(doc, str(path))
