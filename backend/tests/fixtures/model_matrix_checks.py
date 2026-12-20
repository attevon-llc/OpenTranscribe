"""Judging a leg-2e run: which models to run, whether the engine serves one, and what ``/healthz`` leased.

The list, the paths and the word error rate live in ``scripts/lib/model_matrix.py`` (stdlib only,
read by the runner script as well); this module holds the checks only the pytest module and its
unit tests use, so they sit with the tests.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_LIB = Path(__file__).resolve().parents[3] / "scripts" / "lib" / "model_matrix.py"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("model_matrix", _LIB)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("model_matrix", module)
    spec.loader.exec_module(module)
    return module


matrix: Any = _load()
#: ``model_matrix.Model``; the module is loaded by path, so mypy sees no class to name.
type Model = Any
MODELS: Sequence[Model] = matrix.MODELS
by_id = matrix.by_id


def models_from_env(value: str | None) -> list[Model]:
    """The models the runner handed the pytest module: unset means the whole matrix, empty means none."""
    if value is None:
        return list(MODELS)
    return list(by_id(value.split(",")))


def not_served_reason(health: dict, model: Model) -> str | None:
    """Why the engine's ``/healthz`` says it does not serve ``model``, or ``None`` when it does.

    The reason is the engine's own text where it gives one (``whisper_on_demand_skipped``,
    ``parakeet_reason``), so a model that is provisioned but fails to start is reported with it.
    """
    loaded = health.get("loaded_models") or []
    on_demand = health.get("whisper_on_demand") or []
    if model.family == "whisper":
        if model.id in on_demand or model.id in loaded:
            return None
        skipped = [
            r for r in health.get("whisper_on_demand_skipped") or [] if str(r).startswith(model.id)
        ]
        return "; ".join(skipped) or f"{model.id} is neither loaded nor skipped (loaded: {loaded})"
    if health.get("parakeet_state") == "ready" and model.id in loaded:
        return None
    reasons = health.get("parakeet_reason") or []
    detail = "; ".join(str(r) for r in reasons) or f"loaded: {loaded}"
    return f"parakeet_state={health.get('parakeet_state')!r}: {detail}"


def total_leased_mib(health: dict) -> int:
    """MiB leased over every row of ``vram_leases`` (the CUDA context row leases 0)."""
    return sum(int(r.get("leased_mib") or 0) for r in health.get("vram_leases") or [])


def lease_problems(samples: Sequence[dict], model: Model, budget_mb: int) -> list[str]:
    """Where ``/healthz`` samples taken around a job break the card's budget or miss the model.

    Every sample's total lease must fit ``budget_mb``; the model must show a lease row of more than
    zero MiB in at least one sample (it was resident while it served), and that row must fit too.
    """
    if not samples:
        return ["no /healthz sample was taken"]
    problems = [
        f"sample {i}: {total_leased_mib(s)} MiB leased is over the profile budget of {budget_mb} MiB"
        for i, s in enumerate(samples)
        if total_leased_mib(s) > budget_mb
    ]
    rows = [
        int(r.get("leased_mib") or 0)
        for s in samples
        for r in s.get("vram_leases") or []
        if r.get("model") == model.id
    ]
    if not any(r > 0 for r in rows):
        seen = sorted({str(r.get("model")) for s in samples for r in s.get("vram_leases") or []})
        problems.append(f"no vram lease row for {model.id} in any sample (rows: {seen})")
    problems += [
        f"{model.id} leases {r} MiB, over the profile budget of {budget_mb} MiB"
        for r in rows
        if r > budget_mb
    ]
    return problems
