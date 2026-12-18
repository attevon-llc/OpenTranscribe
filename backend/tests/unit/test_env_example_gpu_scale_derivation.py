"""Issue #656 Step 8: the shipped .env.example must never oversubscribe the engine
out of the box.

``deploy/compose/docker-compose.gpu-scale.yml`` derives ``GPU_SCALE_WORKERS`` from
``OT_ENGINE_MAX_INFLIGHT`` when the former is unset — but an explicit, UNCOMMENTED
``GPU_SCALE_WORKERS=4`` in the shipped template overrides that derivation and reproduces the
exact 4-vs-2 contention the derivation exists to prevent (deploy/compose/docker-compose.gpu-scale.yml:33-35's
own comment says as much). This parses the real repo-root ``.env.example`` — a hardcoded
literal here would not catch a regression to the file itself.
"""

from __future__ import annotations

from pathlib import Path

from tests.fixtures.env_documented import reference_default

_REPO_ROOT = Path(__file__).resolve().parents[3]
_ENV_EXAMPLE = _REPO_ROOT / ".env.example"


def _parse_env_example() -> dict[str, str]:
    """Uncommented ``KEY=value`` lines only — a commented-out ``#KEY=value`` must not count as
    set, since that is exactly the "leave it to the derivation" state Step 8 requires.
    """
    values: dict[str, str] = {}
    for raw_line in _ENV_EXAMPLE.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


class TestGpuScaleWorkersDerivation:
    def test_env_example_exists(self):
        assert _ENV_EXAMPLE.is_file()

    def test_gpu_scale_workers_is_not_set_uncommented(self):
        """An uncommented GPU_SCALE_WORKERS overrides deploy/compose/docker-compose.gpu-scale.yml's
        ``${GPU_SCALE_WORKERS:-${OT_ENGINE_MAX_INFLIGHT:-2}}`` derivation outright — today's
        shipped ``GPU_SCALE_WORKERS=4`` against ``OT_ENGINE_MAX_INFLIGHT=2`` is exactly the
        contention issue #656 Step 8 removes.
        """
        values = _parse_env_example()
        assert "GPU_SCALE_WORKERS" not in values, (
            "GPU_SCALE_WORKERS must be commented out in the shipped .env.example so the "
            f"compose derivation from OT_ENGINE_MAX_INFLIGHT applies; found "
            f"GPU_SCALE_WORKERS={values.get('GPU_SCALE_WORKERS')!r} uncommented"
        )

    def test_effective_workers_never_exceeds_engine_max_inflight(self):
        """Simulates the compose derivation directly: with GPU_SCALE_WORKERS unset, the
        effective worker count IS OT_ENGINE_MAX_INFLIGHT — never more.

        The short template sets neither name, so the values are the template's when it sets
        them and otherwise the defaults the generated env reference records from compose.
        """
        values = _parse_env_example()
        derived = reference_default("GPU_SCALE_WORKERS")
        assert derived == "${OT_ENGINE_MAX_INFLIGHT:-2}", derived
        documented = reference_default("OT_ENGINE_MAX_INFLIGHT")
        assert documented is not None, "the env reference records no OT_ENGINE_MAX_INFLIGHT default"
        max_inflight = int(values.get("OT_ENGINE_MAX_INFLIGHT") or documented)
        effective_workers = int(values.get("GPU_SCALE_WORKERS", max_inflight))
        assert effective_workers <= max_inflight
