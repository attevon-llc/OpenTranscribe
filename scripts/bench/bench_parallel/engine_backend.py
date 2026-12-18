"""The ASR family and model a benchmark run asks for, and its proof.

The Rust engine is the only model runtime, so every run uses it. The selection is written to the
stack through the admin API before the first upload, recorded in ``metrics.json``, and checked
afterwards: every completed file's ``asr_provider`` must be the engine runtime the run asked for.
A file served by anything else marks the level ``stable = 'fallback'`` and the run exits non-zero
(the rule ``run_benchmark.py`` already applies to diarization, extended to ASR).

Settings written (the v0.8.0 batch pipeline design notes): the admin setting
``engine.engine_families`` through ``POST /api/admin/engine-settings/update``, and the user's
``asr_family`` through ``PUT /api/user-settings/transcription``. The per-file model is sent as the
upload's ``whisper_model`` parameter.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from uuid import UUID

import requests
from bench_common import sql_fill

FAMILIES = ('auto', 'parakeet', 'whisper', 'light', 'external')
#: Engine runtimes that serve each family; ``asr_provider`` is ``ot-engine/<runtime>``.
FAMILY_RUNTIMES: dict[str, tuple[str, ...]] = {
    'parakeet': ('scriptrs',),
    'whisper': ('ct2', 'native'),
    'light': ('scriptrs', 'ct2', 'native'),
    'auto': ('scriptrs', 'ct2', 'native'),
}
PROVIDER_PREFIX = 'ot-engine/'
_SETTINGS_TIMEOUT_S = 30
#: benchmark_parallel's exit code for a run the engine was asked to serve but something else did.
EXIT_FALLBACK = 3


class SelectionError(ValueError):
    """The requested combination cannot be run."""


@dataclass(frozen=True)
class Selection:
    """The ASR family, per-file model and engine runtime a run asks for."""

    asr_family: str = 'auto'
    asr_model: str = ''
    asr_runtime: str = ''

    def __post_init__(self) -> None:
        """Refuse a family or family/runtime pair the engine cannot serve."""
        if self.asr_family not in FAMILIES:
            raise SelectionError(f'asr family must be one of {FAMILIES}')
        if self.asr_runtime and self.asr_family == 'external':
            raise SelectionError('the external family has no engine ASR runtime')

    @property
    def uses_engine_asr(self) -> bool:
        """Whether the engine runs the ASR (every family except ``external``)."""
        return self.asr_family != 'external'

    def record(self) -> dict[str, str]:
        """What ``metrics.json`` stores under ``selection``."""
        return asdict(self)

    def engine_families(self) -> list[str]:
        """The ``engine.engine_families`` value: the family under test, nothing else."""
        return ['external'] if self.asr_family == 'external' else self._served_families()

    def _served_families(self) -> list[str]:
        # 'auto' lets L2-K route between both runtimes; 'light' is served by the whisper/parakeet
        # runtimes and is enabled with its parent family.
        if self.asr_family in ('auto', 'light'):
            return ['parakeet', 'whisper']
        return [self.asr_family]

    def settings_payloads(self) -> dict[str, tuple[str, str, dict]]:
        """``name -> (method, path, json body)`` for the admin and user settings calls."""
        calls: dict[str, tuple[str, str, dict]] = {
            'engine': (
                'POST',
                '/api/admin/engine-settings/update',
                {'engine_families': self.engine_families()},
            )
        }
        if self.uses_engine_asr:
            calls['user'] = (
                'PUT',
                '/api/user-settings/transcription',
                {'asr_family': self.asr_family},
            )
        return calls


def allowed_providers(sel: Selection) -> tuple[str, ...]:
    """``asr_provider`` values a correctly served file may carry (empty: no ASR assertion)."""
    if not sel.uses_engine_asr:
        return ()
    runtimes = (sel.asr_runtime,) if sel.asr_runtime else FAMILY_RUNTIMES[sel.asr_family]
    return tuple(f'{PROVIDER_PREFIX}{r}' for r in runtimes)


def asr_provenance_verdict(rows: list[list[str]], sel: Selection) -> str:
    """``'yes'`` only when there is a row and every row names an allowed engine runtime.

    A NULL or empty provider and "no rows" fail closed, as ``provenance_verdict`` does for
    diarization. Selections that do not use engine ASR have nothing to assert and return
    ``'yes'``.
    """
    allowed = allowed_providers(sel)
    if not allowed:
        return 'yes'
    return 'yes' if rows and all(r and r[0] in allowed for r in rows) else 'fallback'


def asr_provenance_sql(file_uuids: list[str]) -> str:
    """The ``asr_provider`` of this run's completed files (``UUID()`` rejects anything injectable)."""
    sql: str = sql_fill(
        "SELECT COALESCE(asr_provider, '') FROM media_file "
        "WHERE status = 'completed' AND uuid IN (${ids})",
        ids=[str(UUID(u)) for u in file_uuids] or [''],
    )
    return sql


def apply_selection(sel: Selection, token: str, base_url: str) -> None:
    """Write the selection to the stack; raises ``SelectionError`` on a refused setting."""
    headers = {'Authorization': f'Bearer {token}'}
    for name, (method, path, body) in sel.settings_payloads().items():
        resp = requests.request(
            method, f'{base_url}{path}', headers=headers, json=body, timeout=_SETTINGS_TIMEOUT_S
        )
        if resp.status_code >= 400:
            raise SelectionError(f'{name} settings refused: {resp.status_code} {resp.text[:200]}')


def add_arguments(parser: argparse.ArgumentParser) -> None:
    """The three flags shared by ``benchmark_parallel.py`` and the ``run_benchmark.py`` orchestrator."""
    parser.add_argument(
        '--asr-family',
        default='auto',
        help='The ASR family the engine serves (auto, parakeet, whisper, light or external); the '
        'run sets engine.engine_families / asr_family, records them in metrics.json, and exits '
        f'{EXIT_FALLBACK} when any file was not served by the requested engine runtime.',
    )
    parser.add_argument('--asr-model', default='', help='Per-file ASR model id for every upload.')
    parser.add_argument(
        '--asr-runtime',
        default='',
        help='Pin the expected engine runtime (scriptrs, ct2, native); default: any runtime '
        'that serves the family.',
    )


def selection_from(args: argparse.Namespace) -> Selection:
    """Build the selection from the parsed flags."""
    return Selection(args.asr_family, args.asr_model, args.asr_runtime)


def cli_args(args: argparse.Namespace) -> list[str]:
    """The flags to hand to a child ``benchmark_parallel.py``."""
    pairs = [
        ('--asr-family', args.asr_family),
        ('--asr-model', args.asr_model),
        ('--asr-runtime', args.asr_runtime),
    ]
    return [x for flag, value in pairs if value for x in (flag, value)]
