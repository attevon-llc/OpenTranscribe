"""The models of the ladder, read from the engine's own manifest and model descriptors.

Nothing is typed by hand: an ASR set is a ``[sets.*]`` table of ``engine/models/manifest.toml``
whose name is a Whisper export (``whisper-<id>-native``), a Parakeet set (``parakeet-*``) or a
streaming set (``nemotron-*``), and it is joined to its descriptor in ``engine/config/models.gen.json``
(the catalog id a job names, the family and the runtime that serves it). An ASR set with no
descriptor is an error, so a model added to the manifest cannot silently fall off the ladder.

The streaming Nemotron sets are returned apart, with the reason: the engine serves them to live
sessions only (no descriptor, no per-job selection), so a batch benchmark cannot run them.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path

from paper_bench.systems import REPO

ENGINE_MANIFEST = REPO / 'engine' / 'models' / 'manifest.toml'
ENGINE_DESCRIPTORS = REPO / 'engine' / 'config' / 'models.gen.json'
#: Precisions the engine can serve a model at, by runtime (``engine.proto`` ``ModelSetStatus.
#: precisions``: FP16 for every ``<model>-native`` Whisper set on the CUDA lane, INT8 too where the
#: build has the INT8 encoder; FP32 is the CPU lane only). scriptrs (Parakeet) has no batch switch.
PRECISIONS_BY_RUNTIME: dict[str, tuple[str, ...]] = {
    'native': ('fp16', 'int8'),
    'scriptrs': ('fp16',),
}
STREAMING_PREFIX = 'nemotron-'
LIVE_ONLY = (
    'live streaming model: the engine serves it to live sessions only, so a per-job batch '
    'benchmark cannot select it'
)


class LadderError(ValueError):
    """The manifest, the descriptors or a selection cannot make a ladder."""


@dataclass(frozen=True, slots=True)
class LadderModel:
    """One ASR model the engine can serve per job."""

    set_name: str
    engine_id: str
    catalog_id: str
    family: str
    runtime: str
    english_only: bool
    tier: str
    precisions: tuple[str, ...]

    @property
    def slug(self) -> str:
        """The engine id as a file-name-safe token (no ``_``: score file names split on it)."""
        return self.engine_id.replace('_', '-')


@dataclass(frozen=True, slots=True)
class Unsupported:
    """An ASR set of the manifest that a batch run cannot select, and why."""

    set_name: str
    reason: str


def _is_asr_set(name: str) -> bool:
    whisper = name.startswith('whisper-') and name.endswith('-native')
    return whisper or name.startswith(('parakeet-', STREAMING_PREFIX))


def load_models(
    manifest: Path = ENGINE_MANIFEST, descriptors: Path = ENGINE_DESCRIPTORS
) -> tuple[list[LadderModel], list[Unsupported]]:
    """The ladder's models in manifest order, and the ASR sets that cannot be run per job."""
    sets = tomllib.loads(manifest.read_text(encoding='utf-8')).get('sets', {})
    by_engine_id = {
        d['engine_id']: d for d in json.loads(descriptors.read_text(encoding='utf-8'))['models']
    }
    models: list[LadderModel] = []
    unsupported: list[Unsupported] = []
    for name in sets:
        if not _is_asr_set(name):
            continue
        if name.startswith(STREAMING_PREFIX):
            unsupported.append(Unsupported(name, LIVE_ONLY))
            continue
        engine_id = name.removesuffix('-native')
        desc = by_engine_id.get(engine_id)
        if desc is None:
            raise LadderError(
                f'manifest set {name!r} has no descriptor {engine_id!r} in {descriptors.name}'
            )
        runtime = desc['runtimes'][0]
        models.append(
            LadderModel(
                set_name=name,
                engine_id=engine_id,
                catalog_id=desc['catalog_id'],
                family=desc['family'],
                runtime=runtime,
                english_only=bool(desc['english_only']),
                tier=desc['tier'],
                precisions=PRECISIONS_BY_RUNTIME[runtime],
            )
        )
    return models, unsupported
