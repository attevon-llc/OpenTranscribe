"""The card the installer writes (``GPU_DEVICE_ID``) is the card the engine reserves.

``setup-opentranscribe.sh`` records the user's GPU pick as ``GPU_DEVICE_ID`` (default 0) and
never writes ``ENGINE_GPU_DEVICE_ID``. The shipped overlays used to read only
``ENGINE_GPU_DEVICE_ID`` (default 1 then), so on a one-GPU host the engine asked Docker for a card
that does not exist. The dev launcher exports ``ENGINE_GPU_DEVICE_ID`` itself
(``scripts/lib/engine-overlay.sh``: ``ENGINE_GPU_DEVICE_ID`` > ``GPU_DEVICE_ID`` > 1), so it
never reaches these fallbacks. Docker is not available here, so the Compose interpolation of
the nested default is evaluated by a small stand-in for the documented ``${VAR:-default}``
rule: unset or empty falls to the default, which may itself nest another ``${...}``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]


def _interpolate(text: str, env: dict[str, str]) -> str:
    start = text.find("${")
    if start < 0:
        return text
    depth, end = 0, start
    for end in range(start, len(text)):
        depth += text.startswith("${", end) - (text[end] == "}")
        if depth == 0:
            break
    name, _, default = text[start + 2 : end].partition(":-")
    value = env.get(name) or _interpolate(default, env)
    return text[:start] + value + _interpolate(text[end + 1 :], env)


def _services(name: str) -> dict[str, Any]:
    services: dict[str, Any] = yaml.safe_load((REPO_ROOT / name).read_text())["services"]
    return services


def _engine_reservation() -> str:
    devices = _services("deploy/compose/docker-compose.engine-gpu.yml")["ot-engine"]["deploy"][
        "resources"
    ]["reservations"]["devices"]
    (device_id,) = devices[0]["device_ids"]
    return str(device_id)


def _reported_card() -> str:
    env = _services("deploy/compose/docker-compose.gpu.yml")["celery-cpu-worker"]["environment"]
    (line,) = [item for item in env if item.startswith("ENGINE_GPU_CARDS=")]
    return str(line.split("=", 1)[1])


@pytest.mark.parametrize("resolve", [_engine_reservation, _reported_card])
@pytest.mark.parametrize(
    ("env", "card"),
    [
        ({"GPU_DEVICE_ID": "0"}, "0"),  # the one-GPU installer pick
        ({"GPU_DEVICE_ID": "3"}, "3"),
        ({"GPU_DEVICE_ID": "0", "ENGINE_GPU_DEVICE_ID": "2"}, "2"),  # explicit engine card wins
        # nothing set: the first card, as on any single-GPU host; "never GPU 0" is the dev
        # launcher's own default (test_engine_gpu_overlay_never_names_gpu_zero)
        ({"GPU_DEVICE_ID": "", "ENGINE_GPU_DEVICE_ID": ""}, "0"),
    ],
)
def test_engine_card_resolution(resolve, env, card) -> None:
    assert _interpolate(resolve(), env) == card


def test_manager_message_names_the_real_fallback() -> None:
    line = next(
        row
        for row in (REPO_ROOT / "opentranscribe.sh").read_text().splitlines()
        if "Engine GPU reservation enabled" in row
    )
    assert "default GPU_DEVICE_ID" in line, line
